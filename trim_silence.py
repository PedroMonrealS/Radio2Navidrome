import os
import re
import sys
import subprocess
import tempfile
import shutil

MUSIC_DIR = os.environ.get("MUSIC_DIR", r"Y:\musica\musica")
FFMPEG_BIN = shutil.which("ffmpeg") or (r"C:\Program Files\ffmpeg\ffmpeg.exe" if os.path.exists(r"C:\Program Files\ffmpeg\ffmpeg.exe") else "ffmpeg")
MIN_SILENCE_SEC = 1.5
MID_SILENCE_MIN_SEC = 5.0
NOISE_DB = "-50dB"
AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".wav"}


def get_duration(filepath: str) -> float:
    cmd = [FFMPEG_BIN, "-hide_banner", "-i", filepath]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr)
    if not m:
        return 0.0
    h, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
    return h * 3600 + mins * 60 + secs


def detect_silence_bounds(filepath: str, duration: float):
    """Devuelve (start_trim, end_trim) en segundos si hay silencio >= MIN_SILENCE_SEC."""
    cmd = [
        FFMPEG_BIN, "-hide_banner", "-i", filepath,
        "-af", f"silencedetect=noise={NOISE_DB}:d={MIN_SILENCE_SEC}",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    stderr = res.stderr

    starts = [float(m.group(1)) for m in re.finditer(r"silence_start:\s*([0-9.]+)", stderr)]
    ends = [float(m.group(1)) for m in re.finditer(r"silence_end:\s*([0-9.]+)", stderr)]

    trim_start = 0.0
    trim_end = duration

    # Silencio al inicio (si empieza en <= 0.2s)
    if starts and ends and starts[0] <= 0.2 and ends[0] >= MIN_SILENCE_SEC:
        trim_start = max(0.0, ends[0] - 0.15)  # deja 0.15s de margen natural

    # Silencio al final (si termina cerca del final de la pista)
    if starts:
        last_start = starts[-1]
        # Si no hay silence_end después del último silence_start, o termina en el último 0.5s
        has_end_after = any(e > last_start for e in ends)
        if (not has_end_after or (ends and abs(ends[-1] - duration) < 0.5)) and (duration - last_start) >= MIN_SILENCE_SEC:
            trim_end = min(duration, last_start + 0.15)

    has_trim = (trim_start > 0.2) or (duration - trim_end > 0.2)

    # Detectar silencios largos en mitad de la canción (posible archivo mal grabado/cortado)
    mid_silences = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else duration
        seg_dur = e - s
        if s > 2.0 and e < (duration - 2.0) and seg_dur >= MID_SILENCE_MIN_SEC:
            mid_silences.append((s, e, seg_dur))

    return has_trim, trim_start, trim_end, mid_silences


def trim_file(filepath: str, trim_start: float, trim_end: float) -> bool:
    ext = os.path.splitext(filepath)[1]
    fd, tmp_path = tempfile.mkstemp(suffix=ext)
    os.close(fd)
    try:
        cmd = [
            FFMPEG_BIN, "-y", "-hide_banner", "-loglevel", "error",
            "-i", filepath,
            "-ss", f"{trim_start:.3f}",
            "-to", f"{trim_end:.3f}",
            "-map", "0",
            "-c:v", "copy",  # conserva carátula incrustada sin recodificar
            "-map_metadata", "0",
            tmp_path,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if res.returncode == 0 and os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 1024:
            try:
                os.chmod(filepath, 0o666)
            except Exception:
                pass
            shutil.move(tmp_path, filepath)
            return True
        return False
    except Exception as e:
        print(f"   ⚠️ Error al reemplazar archivo: {e}")
        return False
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


def main():
    apply_changes = "--apply" in sys.argv
    mode = "APLICANDO RECORTES" if apply_changes else "SIMULACIÓN (--dry-run)"
    print(f"🔎 Analizando librería en {MUSIC_DIR} [{mode}]")
    print(f"   Umbral: silencio >= {MIN_SILENCE_SEC}s por debajo de {NOISE_DB}\n")

    scanned = 0
    trimmed = 0
    broken_files = []

    for root, _, files in os.walk(MUSIC_DIR):
        for fname in files:
            ext = os.path.splitext(fname)[1].lower()
            if ext not in AUDIO_EXTS:
                continue
            fpath = os.path.join(root, fname)
            scanned += 1
            dur = get_duration(fpath)
            if dur <= 10.0:
                continue

            has_trim, t_start, t_end, mid_silences = detect_silence_bounds(fpath, dur)
            if mid_silences:
                detalle = ", ".join(f"{s:.1f}s-{e:.1f}s ({d:.1f}s)" for s, e, d in mid_silences)
                print(f"[POSIBLE CORTE / SILENCIO EN MITAD] {fname} -> {detalle}")
                broken_files.append(f"{fpath} | {detalle}")

            if has_trim:
                cut_ini = t_start
                cut_fin = dur - t_end
                print(f"[SILENCIO] {fname} | Inicio: -{cut_ini:.1f}s | Final: -{cut_fin:.1f}s")
                if apply_changes:
                    if trim_file(fpath, t_start, t_end):
                        trimmed += 1
                        print(f"   ✅ Recortado")
                    else:
                        print(f"   ❌ Error recortando")

    if broken_files:
        report_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "canciones_con_cortes.txt")
        with open(report_path, "w", encoding="utf-8") as rf:
            rf.write("\n".join(broken_files))
        print(f"\n⚠️  {len(broken_files)} canciones con silencios largos en mitad guardadas en: {report_path}")

    print(f"\nResumen: {scanned} archivos analizados, {trimmed} recortados, {len(broken_files)} con posibles cortes.")
    if not apply_changes:
        print("Para aplicar los recortes reales, ejecuta: python trim_silence.py --apply")


if __name__ == "__main__":
    main()
