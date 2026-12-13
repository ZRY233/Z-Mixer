from pathlib import Path
from runpy import run_path
from sysconfig import get_platform


root = Path(SPECPATH)
app_info = run_path(str(root / 'app_info.py'))
target = get_platform()
architecture = app_info['WINDOWS_ARCHITECTURES'].get(target)
if architecture is None:
    raise SystemExit(f'Unsupported Windows build target: {target}')
version = '-'.join(app_info['APP_VERSION'].split())
executable_name = f"{app_info['APP_NAME']}-Windows-{architecture}-{version}"
icon = root / 'assets' / 'Z-Mixer.ico'
running_icon = icon.with_name('Z-Mixer-running.ico')
about_icon = icon.with_name('Z-Mixer-about.png')
audio_formats = {'.wav', '.mp3', '.flac', '.ogg', '.aif', '.aiff'}
audio_files = [
    (str(path), 'audio')
    for path in sorted((root / 'audio').iterdir())
    if path.is_file() and path.suffix.lower() in audio_formats
]

icons = [(str(path), 'assets') for path in (icon, running_icon, about_icon)]
analysis = Analysis([str(root / 'app.py')], datas=[*audio_files, *icons])
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, analysis.binaries, analysis.datas,
    name=executable_name, console=False, upx=False, icon=str(icon),
)
