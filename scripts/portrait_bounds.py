"""Build a small, weight-free graph for conservative portrait matching.

For a normalized query q and a window x, split each into its mean on
non-overlapping 4×4 blocks (P) and orthogonal residual (R).
    <q,x> <= <Pq,Px> + ||Rq|| ||Rx||.
Average pooling at unit stride followed by dilated convolution fits *every*
offset, including those between blocks. No assumption about face position.
"""
from __future__ import annotations


def build(path, count=64):
    import numpy as np
    import onnx
    from onnx import helper, numpy_helper, TensorProto

    def tensor(name, shape):
        return helper.make_tensor_value_info(name, TensorProto.FLOAT, shape)

    nodes, constants = [], []
    inputs = [tensor("p", [count, 3, 117, 185])]
    output = []

    def op(kind, name, *args, **attrs):
        nodes.append(helper.make_node(kind, list(args), [name], **attrs))
        return name

    def const(name, data):
        constants.append(numpy_helper.from_array(np.asarray(data, dtype="float32"), name))
        return name

    def channels(name, value):
        return op("ReduceSum", name, value, axes=[1], keepdims=1)

    def pool(name, value, size):
        col = op("AveragePool", name + "_col", value, kernel_shape=[size, 1])
        return op("AveragePool", name, col, kernel_shape=[1, size])

    # Pixel values in [-1,1]. Compute the energy of a patch, and of its
    # projection, separately. Subtracting channel means cancels for R.
    small = op("AveragePool", "pooled", "p", kernel_shape=[4, 4])
    energy = channels("energy", op("Mul", "sq", "p", "p"))
    projected = channels("coarse", op("Mul", "sq_pool", small, small))
    eps = const("eps", [1.e-6])
    flat = const("flat", [.001])
    one = const("one", [1.])
    for side in (68, 72, 76):
        suffix = str(side)
        w = side // 4

        def step(kind, name, *args, **kw):
            return op(kind, name + suffix, *args, **kw)

        mean = pool("m" + suffix, "p", side)
        second = pool("v" + suffix, energy, side)
        meansq = channels("c" + suffix, step("Mul", "m2", mean, mean))
        variance = step("Sub", "var", second, meansq)
        norm = step("Sqrt", "norm", step("Max", "safe", variance, eps))
        col = const("vert" + suffix, np.full((1, 1, w, 1), 1/w))
        row = const("hor" + suffix, np.full((1, 1, 1, w), 1/w))
        pooled = step("Conv", "ph", projected, col, kernel_shape=[w, 1], dilations=[4, 1])
        coarse = step("Conv", "pv", pooled, row, kernel_shape=[1, w], dilations=[1, 4])
        err = step("Sqrt", "err", step("Max", "floor", eps, step("Sub", "diff", second, coarse)))
        q, r = "q"+suffix, "rq"+suffix
        inputs.extend([tensor(q, [10, 3, w, w]), tensor(r, [1, 10, 1, 1])])
        dot = step("Conv", "dot", small, q, kernel_shape=[w, w], dilations=[4, 4])
        raw = step("Add", "upper", dot, step("Mul", "residual", err, r))
        bound = step("Div", "corr", raw, norm)
        # A nearly constant patch has poorly conditioned normalized scores.
        # Force exact matching for that portrait rather than pruning it.
        full = step("Where", "all", step("Less", "dark", variance, flat), one, bound)
        output.append(step("ReduceMax", "max", full, axes=[2, 3], keepdims=0))
    op("Max", "scores", *output)
    graph = helper.make_graph(nodes, "portrait_bounds", inputs, [tensor("scores", [count, 10])],
                              initializer=constants)
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 12)], ir_version=8)
    onnx.checker.check_model(model)
    onnx.save(model, path)
