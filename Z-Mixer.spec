from pathlib import Path


root = Path(SPECPATH)
audio_formats = {'.wav', '.mp3', '.flac', '.ogg', '.aif', '.aiff'}
audio_files = [
    (str(path), 'audio')
    for path in sorted((root / 'audio').iterdir())
    if path.is_file() and path.suffix.lower() in audio_formats
]

analysis = Analysis([str(root / 'app.py')], datas=audio_files)
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, analysis.binaries, analysis.datas,
    name='Z-Mixer', console=False, upx=False,
)
