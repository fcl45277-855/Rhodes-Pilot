# Windows 安装版构建说明

[下载现成安装包](https://github.com/fcl45277-855/Rhodes-Pilot/releases/latest/download/Rhodes-Pilot-Setup-x64.exe) · [首次使用](../README.md#第一次安装)

以下命令供维护者使用。请在 Windows x64 单独克隆公开仓库，准备 Python 3.13、Git 和 Inno Setup 7.1.1。将 `$iscc` 改为本机编译器路径。从仓库根目录运行，构建目录需要全新、空白且位于项目外部。

```powershell
$ErrorActionPreference = 'Stop'
$iscc = 'C:\Program Files\Inno Setup 7\ISCC.exe'
$work = (New-Item -ItemType Directory (Join-Path $env:TEMP ([guid]::NewGuid().ToString()))).FullName
$archive = Join-Path $work 'python.tar.gz'
$url = 'https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-x86_64-pc-windows-msvc-install_only_stripped.tar.gz'
Invoke-WebRequest -Uri $url -OutFile $archive
if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne '8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932') { throw 'Python archive mismatch' }
tar.exe -xf $archive -C $work
if ($LASTEXITCODE) { throw 'Extraction failed' }
& "$work\python\python.exe" -B -I -X utf8 -m pip --isolated install --no-compile --no-cache-dir --only-binary=:all: --index-url https://pypi.org/simple -r installer/requirements-app.txt
if ($LASTEXITCODE) { throw 'Dependency installation failed' }
python -B -X utf8 installer/build.py --runtime "$work\python" --compiler $iscc --out "$work\output"
```

构建脚本从公开仓库的 Git 索引导出文件，跳过运行时缓存和带构建机绝对路径的命令行启动器。发布前核查暂存区、运行环境来源和输出的 SHA256SUMS.txt。请勿用个人开发环境、已启动过的安装目录或私人仓库打包。

## 离线验收

在全新测试目录静默安装，参数 `/TESTINSTALL=1` 跳过快捷方式、卸载注册和首次自动启动。常规安装不传这个参数。

```powershell
$dest = Join-Path $work '安装 测试'
$setup = Start-Process "$work\output\Rhodes-Pilot-Setup-x64.exe" -ArgumentList "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /TESTINSTALL=1 /DIR=`"$dest`"" -WindowStyle Hidden -Wait -PassThru
if ($setup.ExitCode) { throw 'Install failed' }
Set-Location -LiteralPath $dest
.\runtime\python.exe -E -s -B -X utf8 installer/first_run.py --self-test
.\runtime\python.exe -E -s -B -X utf8 rhodes.py verify
.\runtime\python.exe -E -s -B -X utf8 check_mcp.py
.\runtime\python.exe -E -s -B -X utf8 blackflow/desktop_app/app.py --selftest
```

识别组件由 `maa_bundle.py` 在用户首次配置时复用或下载，安装器本身不含 MaaCore 和游戏资源。升级时分别核对官方版本、包大小、SHA-256、解压目录结构与资源清单，再重新跑离线测试和安装测试。
