# Copilot screen actions

A local Copilot JSON file can use `Click` and `Swipe` alongside deployment and skill actions. MAA sends them to the game through the connected controller. Coordinates refer to the **1280 × 720 game image**. Your monitor size and Windows display scaling have no bearing on them.

## Specify a target

A rectangle has four integers, `[x, y, width, height]`. Booleans are invalid. Both dimensions must be positive, and the entire rectangle must fit inside the game image. A 1 × 1 rectangle targets one pixel.

```json
[
  {"type":"Click", "rect":[800,430,1,1]},
  {"type":"Swipe", "begin":[980,670,1,1], "end":[820,330,1,1], "duration":1000}
]
```

The swipe in this example takes one second. If you supply `duration`, use a positive integer in milliseconds. Otherwise MAA uses its default. Fields such as `pre_delay`, `post_delay` and battle conditions keep their usual MAA behavior.

## Check the stage before running

The observer requires a capture normalized to 1280 × 720. The coordinate check only tells you that a target fits in the image. Aspect ratio, UI layout, camera position, operator order and timing can all change what the controller hits. Compare the game image with the author's requirements before running the script.

After verifying the stage, use `run-copilot`. The Rhodes Pilot entry point checks operator requirements and disables support units and sanity potions. It rejects `Command` actions. The battle-only `resume` interface does not accept `Click` or `Swipe`.

## Validation and attribution

On November 1, 2026, a screen-action script credited to 萨拉托加 on [PRTS Copilot 108697](https://prts.plus/copilot/108697) cleared CN TL-10 with three stars. A recorded rerun also earned three stars on Windows with MuMu, MAA Core 6.20.1 and maa-cli 0.7.5.

The author supplied the deployment coordinates and timing. This project added adapter support and validation. The archive excludes the third-party script and account logs. Other stages and scripts need their own checks.
