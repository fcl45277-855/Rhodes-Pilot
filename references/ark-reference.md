# ark 读屏和操作命令

在项目根目录打开 PowerShell。只看当前画面，用 `python -X utf8 rhodes.py see`。要执行下文的 `ark '命令'`，写成 `python -X utf8 rhodes.py ark '命令'`，把整段指令放在同一对引号里。旧命令 `ark stop` 在这里写作 `python -X utf8 rhodes.py stop`，只会停掉识别服务。暂停探索请用 `python -X utf8 rhodes.py pause`。

## 截图、文字识别和点击怎么配合

下图是早期 Bash 客户端的调用过程。本项目由 `rhodes.py` 联系本机的 arkd 服务，无需单独安装 Bash。文中的耗时和模板数量取自当时的测试环境。

```
ark (bash + curl, ~0.1s)  ──HTTP 127.0.0.1:17317──▶  arkd (常驻 Python)
                                                      ├─ MaaFramework AdbController：MuMu 直连截图 ~15ms，MaaTouch 点击
                                                      ├─ PP-OCR（MAA 自带模型，DirectML GPU）：全屏 ~0.2s，小区域 ~0.05s
                                                      ├─ OpenCV 模板匹配：MAA 的 2900 张模板，单次 1–10ms
                                                      └─ MAA tasks.json：近 4000 个命名节点（文字/模板 + ROI）
```

- 识别服务在 `recognition/scripts/arkd.py`，场景规则在 `recognition/data/scenes.json`。下文的 `scripts/` 都相对于 `recognition/`。
- 运行时目录 `~/.arkfast/`：`venv/`、`arkd.log`、`shots/`（最近 40 张）、`points.json`、`learned.md`、可选 `config.json`。
- `config.json` 可选键：`adb`、`address`、`maa_resource`（数组）、`ocr_device`（auto|cpu）、`min_score`（0.6）、`settle_max`（1.5 秒）、`find_timeout`（4 秒）。
- 第一次发请求时，项目会自动启动 arkd。连续 8 小时没收到请求，服务会退出。改过 arkd.py 或 scenes.json 后，先用上面的停止命令（旧写法 `ark stop`），下次启动时就会读到改动。

- `scripts/arkinfo.py`：按场景解析 `# info:` 行（专精等级、选中干员、加工站、模组、关卡、结算…）；新增界面的解析器加在这里并在 `HANDLERS` 注册。
- arkd 把遇到的新画面和识别文字存到 `~/.arkfast/atlas/`，去重后最多留 500 份，跳过战斗和加载页。分享截图前先遮住账号信息。
  复查误判时，用 `ark 'load ~/.arkfast/atlas/xxx.jpg; see'` 重现当时的画面，用 `ark 'score 模板A 模板B x,y,w,h'` 看模板原始分数。

## 何时点击、等待和停止

- 每次读实机都会重新截图。离线检查用 `load` 指定图片。
- `tap 文字` 会在 `find_timeout`（默认 4 秒）内每隔约 0.2 秒重新截图查找目标。转场后通常不用另加固定延时。
- `tap 文字/@节点` 最多等 1.6 秒，跟着目标更新位置。连续两帧位置相同才视为静止，减少转场时点偏的机会。
- `tap` 后会等画面稳定。画面变化后约 0.22 秒内保持不变就返回。一直没变化则等 0.45 秒，最长等到 `settle_max`。首页有动态背景，可能等到上限。
  如果下一步依赖新页面，接上 `wait 文字`。确实要连续点击时可以加 `nowait` 跳过等待。
- `wait A|B 秒`：任一出现即返回，并在日志里写明是哪一个；超时 = FAIL。
- **加载感知**：画面是加载页（中央加载图标或 `Loading` 字样）时，`tap 文字` 的重试时限自动延长（最多 +25 秒），`until/while` 循环暂停点击直到加载结束（最多 45 秒）。
- `until A tap B [max=10] [gap=1.0] [every=0]`：每次点击后先在 `gap` 秒内轮询条件，满足立即返回；`every` 是每次点击后的额外固定间隔。
- 某一步失败，脚本就会跳过余下步骤并输出当前画面。先确认上一步有没有生效，再决定是否重试。
- 输出：每步一行 `ok 命令 结果 [耗时]`，最后一行 `# total`；脚本里有过动作则结尾自动 `see`（首行写 `quiet` 可关掉）。
- 两帧的像素完全相同时，程序直接沿用上一次的全屏 OCR 结果，仍要花时间截图和比对。
- **增量识别**：与上一次识别过的画面相比只变了不到 15% 时，只对变化的矩形重新 OCR（CPU 引擎，约 20–60 毫秒），其余文字沿用；变化大时整屏走 GPU（约 0.15–0.3 秒）。
  小区域（`see x,y,w,h`、`wait 文字@区域`、流程命令内部）走 CPU 引擎，约 15–50 毫秒。`ark stats` 里的 `reused/partial` 是两种省时路径的命中次数，`last dump ms` 是最近一次各阶段耗时。
- `scripts/arkflow.py` 负责 `open`、`module` 等连续操作。扩展流程时，可用 `wait_text` 等局部文字出现，用 `e.drag` 翻页，省去每步等待整屏静止的时间。

## 目标匹配细节

- 归一化：NFKC（全角→半角）、去空格、忽略大小写。
- 先找完全相同的文字，再找以目标开头的文字，最后找包含目标的文字。命中多处时，默认按阅读顺序点第一处，结果会提示 `(N matches, used #1)`。核对落点后，可用 `#n` 或 `@区域` 限定目标。
- 包含匹配时点击位置按字符比例落在子串中心（应对 OCR 把相邻两个按钮连成一个框）。
- 区域名：`top`(y<180) `bottom`(y≥540) `left` `right` `tl` `tr` `bl` `br` `center` `all`。带区域时只对该区域做 OCR，更快也更不易误中。
- `@名字` 解析顺序：MAA 任务节点（含 baseTask / `A@B` 继承；支持 MatchTemplate、OcrDetect、JustReturn）→ 内置图标控件（back/menu/confirm/cancel/close/skip/loading）→ 同名模板文件（全屏匹配，阈值 0.8）。

## 常用命令示例

下面保留了 Bash 写法。第 4 例里的 `ark -` 是旧客户端的多行输入方式。在 PowerShell 里，把 EOF 之间的各行用分号连起来，作为一个字符串传给 `rhodes.py ark`。

```bash
# 1) 导航 + 断言 + 操作，一次往返
ark 'goto base; wait 进驻总览 15; tap 加工站; wait 设施信息 6'

# 2) 无字按钮（如数量 + 号）：先 shot 定位一次，mark 下来以后复用（下面的坐标只是示例）
ark 'mark 数量加号 1000,300'
ark 'tap :数量加号 *5 nowait; settle; see right'

# 3) 连续领取
ark 'while 领取 tap 领取 max=20'

# 4) 列表里找某个干员，找不到就翻页（最多翻 3 页）
ark - <<'EOF'
ifnot 蓝毒 then swipe left
ifnot 蓝毒 then swipe left
ifnot 蓝毒 then swipe left
tap 蓝毒
EOF

# 5) 只看一小块图（图标/头像）
ark 'shot 380,250,900,200'     # 返回 jpg 路径 → Read；图内坐标 + (380,250) = 点击坐标

# 6) 预演：只算落点不点击
ark 'dry; tap 确认@br; tap @StartButton2'

# 7) 离线分析一张截图（调试规则用，自动 dry）
ark 'load C:/path/to/screenshot.png; see'
```

## 批量读取的 HTTP 接口

逐个检查干员的模组、专精或关卡状态时，可以把重复步骤写进脚本。日常操作优先用 `rhodes.py ark`，它会检查识别服务，并在操作期间锁住设备，避免和另一个任务抢输入。
下例展示本机 HTTP 请求和返回字段。它会实际点击，且不会经过上面的设备锁。只有在确认服务和设备都正确、没有其他任务操作游戏时才直接调用。早期测试里，每次启动 `subprocess` 执行 `bash -lc ark …` 约需 0.5 秒，复用服务可以省去这部分时间。

```python
import json, urllib.request

def ark(script, as_json=True):
    body = ("json; " + script) if as_json else script
    req = urllib.request.Request("http://127.0.0.1:17317/run", data=body.encode("utf-8"))
    out = urllib.request.urlopen(req, timeout=900).read().decode("utf-8")
    return json.loads(out) if as_json else out

r = ark("tap 结城理; wait 精英化 6")       # 脚本首行加 json → 返回结构化结果
# r = {"ok": true, "fail": null, "log": ["ok tap …", …], "ms": 812,
#      "scene": "oper_detail", "widgets": ["back@89,38", …],
#      "info": ["干员=结城理 精英2 Lv90 … 专精 S1=专0 S2=专0 S3=专3 … 模组=ORIGINAL", "可点: …"],
#      "texts": [{"t": "结城理", "x": 151, "y": 534, "s": 0.99}, …]}
if not r["ok"]:
    print("failed:", r["fail"], "scene:", r["scene"])
```

- 可先用 `ark stats` 查看运行状态。通过项目入口调用时，服务会按需启动。
- 用 `r["ok"]`、`r["scene"]` 和 `r["info"]` 判断进度，用 `r["texts"]` 核对名字。OCR 偶尔会认错一两个字，找不到的对象留到最后单独查。
- 找不在当前页的对象用 `seek 名字`，不要自己数页数。
- 长任务可以定期把进度写进 JSON。中途退出时，先核对已完成的步骤，避免重复合成或升级。

## 什么时候要看截图（`shot`）

- 目标是纯图标且 `ark 'nodes 关键词'` 找不到模板（材料图标、干员头像、未读红点、地图节点）。
- OCR 把艺术字读坏了（输出里带 `?` 或缺字）且该文字决定下一步。
- 需要确认颜色或勾选状态，例如代理指挥是否已勾选。先看 `# info:`，没读准再看图，别靠试点来判断。

只截目标附近的一块就够了。位置稳定的按钮可以用 `mark` 记下坐标。界面布局、缩放或版本变了，要重新核对落点。

## 排障

| 现象 | 处理 |
|---|---|
| `target not found: X` | 看 FAIL 后附带的画面：文字是否被读成别的字（用 `/正则/` 或相邻文字 + 偏移）、是否是图标（用 widgets / @节点 / shot） |
| `(2 matches, used #1)` 点错 | 加 `#2` 或 `@区域` |
| 点了没反应 | 可能点早了（动画中）→ 前面加 `wait 该页特征文字`；或该按钮当前不可用（灰色）→ `shot` 确认 |
| `unexpected screenshot size` | 游戏不是 16:9 横屏；检查模拟器分辨率 |
| `arkd not ready` / 连接失败 | 确认 MuMu 已启动，检查 ADB 地址。可用 `ark retry` 重试，再查 `~/.arkfast/arkd.log` |
| OCR 慢 | 用 `ark stats` 看 `ocr_device`。如果打算用 GPU 却没有显示 directml，检查显卡驱动和配置。选择 CPU 模式时，识别通常会慢些 |
