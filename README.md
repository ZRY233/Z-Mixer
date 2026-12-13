# Z-Mixer

Windows 上的 Python 界面，把实体麦克风和选中的预设音频混在一起，通过虚拟麦克风送给 OBS、语音聊天或录音软件。

## 下载和使用

从 [GitHub Releases](https://github.com/ZRY233/Z-Mixer/releases/latest) 下载适合你电脑架构的 Windows EXE，放进可写入的文件夹后双击运行。EXE 自带运行环境和预设音频。首次启动会在 EXE 旁边生成 `audio` 目录和 `config.json`。

默认启动时会在后台检查 GitHub Releases。点击左上角「Z-Mixer」，可在「关于」窗口开关自动检查、选择更新渠道或手动「检查更新」。默认渠道只检查正式版，Beta 渠道也检查 Beta 版。发现版本更高且架构匹配的 EXE 时，会提示打开对应的下载页面。

1. 安装 [VB-CABLE](https://vb-audio.com/Cable/) 后打开 Z-Mixer。
2. 在 Z-Mixer 里将「麦克风输入」设为实体麦克风，「混音输出」设为 `CABLE Input`。
3. 在语音或录音软件里将麦克风设为 `CABLE Output`。使用 OBS 时，将它添加为「音频输入采集」。
4. 双击预设即可播放。开启混音时，预设会送到 `CABLE Output`。关闭混音时，双击会用本机耳机或扬声器试听，也可以点击「试听」按钮。

在「音频预设」里点击「快捷键」，双击要绑定的预设即可录入，也可以选中预设后点击「录入快捷键」。直接按下单键或组合键，或在「手动选择」里选键、按需勾选 Ctrl、Alt、Shift，再点击「应用」。录入时可点击「取消录入」。工具在后台也能按键播放，绑定会保存到 `config.json`。

勾选「并行播放」后，播放或试听另一段预设时会继续播放已有的音频。正在播的预设在列表中加粗，条目底色显示播放进度。右键点击该行即可停止。也可以选中预设后点击「停止播放」或「停止试听」。

「麦克风规格」默认收起，标题行显示采样率、声道和位深。开启混音前，点击「展开」可以调整这三项设置。程序会记住上次的展开或收起状态。采样率用于整条混音流，声道和位深用于麦克风输入。开启混音后，标题行会显示实际使用的规格。

工具启动时从 `config.json` 读取系统音频开关和来源。初始配置为关闭采集、等待选择来源。开启混音、勾选「接入系统音频」并选择来源后，对应应用的播放声音会进入虚拟麦克风，可用「系统音量」单独调整。采集使用 Windows 进程回环，自动排除本工具的试听、混音输出和监听。此功能需要支持进程回环的 Windows 版本。[Microsoft 进程回环说明](https://learn.microsoft.com/en-us/samples/microsoft/windows-classic-samples/applicationloopbackaudio-sample/)

点击「接入系统音频」旁边的来源按钮，勾选「全部」，或同时勾选多个进程，然后点击「应用」。选中的进程及其子进程会一起进入混音，重叠的进程树只采集一次。各软件继续通过原来的设备播放。软件退出或重启后，请重新选择。

来源按钮会保留原来的来源文字。接入中时末尾显示旋转线条，接入完成时显示勾号。

系统音频开关和选中的程序保存在 `config.json` 的 `system_audio_sources`。其中 `enabled` 是开关，`mode` 可设为 `none`、`all` 或 `processes`，`programs` 记录 `executable`、`path` 和 `title`。工具按可执行文件路径匹配运行中的进程，遇到多个实例时用窗口标题辅助区分。未匹配的程序会跳过采集，配置会保留。在来源列表取消勾选标为「未匹配」的条目并应用，即可删除对应记录。

勾选「本机监听」后，在旁边的三个复选框里选择麦克风、预设音频和已接入的系统音频。勾选后立即生效，几路可以任意组合，选择会保存。监听沿用主界面的各路音量与静音设置。系统声音已经从耳机播放时，可以只监听麦克风和预设，避免重复听到系统声音。

点击「打开目录」可以打开项目的 `audio` 目录。将 WAV、MP3、FLAC、OGG 或 AIFF 文件放入该目录，它们会自动出现在预设列表中。「添加音频」也可以引用其他位置的文件。

选中预设后点击「移除」，弹窗会显示文件的完整路径。

- 对于 `audio` 目录里的音频，点击「删除文件」会把原文件移到 Windows 回收站。还原到原目录后，音频会自动重新出现在预设列表中。
- 对于手动导入的外部音频，点击「仅移除记录」会保留原文件。点击「同时删除文件」会移除记录，并将原文件移到 Windows 回收站。

点击「下点音频」打开[在线音效库](https://z-mixer.zhangruiyang.top/#library)。可按名称、文件名或分类搜索，查看时长和文件大小。双击音效或点击「试听」可在本机播放当前音效并查看进度。

勾选每行左侧的复选框可批量添加音效。按住 Shift 点击另一行可连续选择，按住 Ctrl 点击可单独选中或取消某一行。点击表头复选框可全选或清空当前搜索结果，Ctrl+A 也可全选。更改搜索条件时，只保留仍在结果中的选项。

点击「一键添加」或「添加 N 段」将音频保存到 `audio`。已添加的音频会自动跳过，同名但内容不同的文件会自动加序号。点击「刷新」可重新核对本地文件和网站清单，也可以「打开网页浏览」。

项目根目录的 `config.json` 保存音频设备、采样格式、各路音量、监听选项和手动添加的预设路径。关闭工具后可以直接编辑，重新开启时生效。配置不存在时会生成新文件，首次迁移时也会尝试读取 `%LOCALAPPDATA%\StreamTool\settings.json`。JSON 损坏时会重建，并将原始内容保存在项目目录下的 `config.invalid-*.json`。

勾选「仅显示文件名」，预设会按多列排列。拉宽窗口会根据空间增加列数，拉高会显示更多行。取消勾选可以查看文件所在目录。

`audio` 自带 Windows XP 开机和关机 WAV，来源为 [BrycesPix 的 Windows XP 声音存档](https://lelegofrog.github.io/winwavxp.html)。

五段《吉伊卡哇》短音效来自 Myinstants 社区上传的 MP3。[乌萨奇·呀哈](https://www.myinstants.com/en/instant/usagi-yahaaaaaa-49847/)、[乌萨奇·乌拉](https://www.myinstants.com/en/instant/wula-70712/)、[小八·喂](https://www.myinstants.com/en/instant/hachiware-oi-6090/)、[吉伊·不要](https://www.myinstants.com/en/instant/chiikawa-yada-9237/)、[飞鼠·怪叫](https://www.myinstants.com/en/instant/momonga-silly-noise-42242/)。

## 从源码运行和打包

在 Windows 上安装 Python 后，双击 `start.cmd`。首次启动会创建 `.venv` 并安装依赖。以下命令会在 `dist` 目录生成单文件 EXE，例如 `Z-Mixer-Windows-x64-26.2.exe`。

```powershell
.\.venv\Scripts\python.exe -m pip install PyInstaller
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm Z-Mixer.spec
```
