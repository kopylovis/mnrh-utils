"""Сжатие видео в MP4 для воспроизведения и отправки."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
from mnrhlib import BAD, OK, WARN, result, tilde


def size(n):
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.1f} {unit}"
        n /= 1024


def destination(source, output):
    if output:
        path = Path(output).expanduser().absolute()
        if path.suffix.lower() != ".mp4":
            raise ValueError("Укажи выходной файл с расширением .mp4")
        if os.path.lexists(path):
            raise ValueError(f"Файл уже существует · {path}")
        return path
    path = source.with_suffix(".mp4")
    number = 2
    while os.path.lexists(path):
        path = source.with_name(f"{source.stem} ({number}).mp4")
        number += 1
    return path


def audio_options(source):
    probe = result(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                    "stream=codec_name", "-of", "csv=p=0", str(source)])
    if probe.returncode:
        raise ValueError(f"Не удалось прочитать видео · {probe.stderr.strip()}")
    if not probe.stdout.strip():
        return ["-an"]
    codec = ["copy"] if probe.stdout.strip() == "aac" else ["aac", "-b:a", "192k"]
    return ["-map", "0:a:0", "-c:a", *codec]


def convert(source, target, crf):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise ValueError("Нужны ffmpeg и ffprobe. Установка через Homebrew · brew install ffmpeg")
    before = source.stat().st_size
    audio = audio_options(source)
    print(f"Сжимаю · {tilde(str(source))} · {size(before)} · CRF {crf}", flush=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".mnrh-video-") as folder:
        temp = Path(folder) / "video.mp4"
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-n", "-xerror",
               "-abort_on", "empty_output_stream", "-i", str(source), "-map", "0:V:0", *audio,
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-preset", "fast",
               "-crf", str(crf), "-pix_fmt", "yuv420p", "-fps_mode", "vfr", "-movflags", "+faststart"]
        if sys.stderr.isatty():
            cmd.append("-stats")
        if subprocess.run([*cmd, str(temp)]).returncode:
            raise ValueError("FFmpeg не смог сжать видео")
        after = temp.stat().st_size
        temp.chmod(0o600)
        # Не заменяем чужой файл, даже если он появился во время конвертации.
        os.link(temp, target)
    print(f"{OK} {tilde(str(target))}")
    print(f"{size(before)} → {size(after)} ({(after / before - 1):+.1%})")
    if after >= before:
        print(f"{WARN} Размер не уменьшился. Попробуй увеличить --crf.")


def main():
    parser = argparse.ArgumentParser(prog="mnrh video", allow_abbrev=False,
                                     description="Сжать видео в MP4 (H.264). Исходник останется на месте.")
    parser.add_argument("file", metavar="файл", help="путь к видео, например запись.mov")
    parser.add_argument("-o", "--output", metavar="файл.mp4", help="сохранить по этому пути без перезаписи")
    parser.add_argument("--crf", type=int, default=22, metavar="N",
                        help="от 1 до 51, по умолчанию 22. Чем больше, тем сильнее сжатие и ниже качество")
    args = parser.parse_args()
    if not 1 <= args.crf <= 51:
        parser.error("--crf должен быть от 1 до 51")
    try:
        source = Path(args.file).expanduser().absolute()
        if not source.is_file():
            raise ValueError(f"Не найден файл · {source}")
        convert(source, destination(source, args.output), args.crf)
    except KeyboardInterrupt:
        print("\nОтменено", file=sys.stderr)
        return 130
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"{BAD} {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
