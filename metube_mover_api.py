import os
import re
import shutil
import unicodedata
from flask import Flask, request, jsonify

app = Flask(__name__)

# Configura estas rutas según el PC donde ejecutes este script:
METUBE_DOWNLOAD_DIR = os.environ.get("METUBE_DOWNLOAD_DIR", r"C:\metube\downloads")
NAS_MUSIC_DIR = os.environ.get("NAS_MUSIC_DIR", r"Y:\musica\musica\YouTube")
PORT = int(os.environ.get("MOVER_PORT", 5005))


def _normalize(text: str) -> str:
    text = (text or "").lower()
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


@app.route("/move", methods=["POST", "GET"])
def move_song():
    data = request.get_json(silent=True) or {}
    song_name = (data.get("song") or request.args.get("song") or "").strip()
    if not song_name:
        return jsonify({"success": False, "message": "Falta el parámetro 'song'"}), 400

    if not os.path.isdir(METUBE_DOWNLOAD_DIR):
        return jsonify({"success": False, "message": f"No existe carpeta origen: {METUBE_DOWNLOAD_DIR}"}), 500

    os.makedirs(NAS_MUSIC_DIR, exist_ok=True)
    target_words = [w for w in _normalize(song_name).split() if len(w) > 1]
    if not target_words:
        return jsonify({"success": False, "message": "Nombre de canción inválido"}), 400

    moved_files = []
    for fname in os.listdir(METUBE_DOWNLOAD_DIR):
        if not fname.lower().endswith(".mp3"):
            continue
        if fname.endswith(".part") or fname.endswith(".ytdl"):
            continue

        norm_fname = _normalize(os.path.splitext(fname)[0])
        if all(w in norm_fname for w in target_words):
            src = os.path.join(METUBE_DOWNLOAD_DIR, fname)
            dst = os.path.join(NAS_MUSIC_DIR, fname)
            shutil.move(src, dst)
            moved_files.append(fname)

    if not moved_files:
        return jsonify({"success": False, "message": f"No se encontró ningún MP3 para '{song_name}'"}), 404

    return jsonify({"success": True, "moved": moved_files, "destination": NAS_MUSIC_DIR})


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok", "source": METUBE_DOWNLOAD_DIR, "destination": NAS_MUSIC_DIR})


if __name__ == "__main__":
    print(f"🚚 MeTube Mover API escuchando en http://0.0.0.0:{PORT}")
    print(f"   Origen MeTube: {METUBE_DOWNLOAD_DIR}")
    print(f"   Destino NAS:   {NAS_MUSIC_DIR}")
    app.run(host="0.0.0.0", port=PORT)
