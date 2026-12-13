import os
import re
import sys
import time
import requests
from mutagen.id3 import ID3, APIC, ID3NoHeaderError

MUSIC_DIR = os.environ.get("MUSIC_DIR", r"Y:\musica\musica")


def has_embedded_cover(filepath: str) -> bool:
    try:
        tags = ID3(filepath)
        return any(k.startswith("APIC") for k in tags.keys())
    except ID3NoHeaderError:
        return False
    except Exception:
        return True  # ante la duda no tocar


def get_artist_title(filepath: str):
    artist, title = "", ""
    try:
        tags = ID3(filepath)
        if "TPE1" in tags:
            artist = str(tags["TPE1"].text[0]).strip()
        if "TIT2" in tags:
            title = str(tags["TIT2"].text[0]).strip()
    except Exception:
        pass

    if not artist or not title:
        fname = os.path.splitext(os.path.basename(filepath))[0]
        fname = re.sub(r"^\d+[\s\.\-]+", "", fname)
        if " - " in fname:
            parts = fname.split(" - ", 1)
            artist = artist or parts[0].strip()
            title = title or parts[1].strip()
        else:
            title = title or fname.strip()
    return artist, title


def fetch_itunes_cover(artist: str, title: str):
    query = f"{artist} {title}".strip()
    if not query:
        return None
    try:
        r = requests.get(
            "https://itunes.apple.com/search",
            params={"term": query, "entity": "song", "limit": 1},
            timeout=10,
        )
        results = r.json().get("results") or []
        if not results:
            return None
        art_url = results[0].get("artworkUrl100")
        if not art_url:
            return None
        hi_res = art_url.replace("100x100bb", "600x600bb")
        img = requests.get(hi_res, timeout=10)
        if img.status_code == 200 and len(img.content) > 1024:
            return img.content
    except Exception:
        pass
    return None


def embed_cover(filepath: str, img_bytes: bytes) -> bool:
    try:
        try:
            tags = ID3(filepath)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=img_bytes))
        tags.save(filepath)
        return True
    except Exception as e:
        print(f"   ⚠️ Error guardando carátula: {e}")
        return False


def main():
    apply_changes = "--apply" in sys.argv
    mode = "APLICANDO CARÁTULAS" if apply_changes else "SIMULACIÓN (--dry-run)"
    print(f"🎨 Buscando MP3 sin carátula en {MUSIC_DIR} [{mode}]\n")

    scanned = 0
    missing = 0
    updated = 0

    for root, _, files in os.walk(MUSIC_DIR):
        has_folder_cover = any(f.lower() in {"cover.jpg", "cover.png", "folder.jpg"} for f in files)
        if has_folder_cover:
            continue
        for fname in files:
            if not fname.lower().endswith(".mp3"):
                continue
            fpath = os.path.join(root, fname)
            scanned += 1
            if has_embedded_cover(fpath):
                continue

            missing += 1
            artist, title = get_artist_title(fpath)
            print(f"[SIN CARÁTULA] {fname} -> buscando '{artist} - {title}'")
            if apply_changes:
                img = fetch_itunes_cover(artist, title)
                if img and embed_cover(fpath, img):
                    updated += 1
                    print("   ✅ Carátula incrustada")
                else:
                    print("   ❌ No encontrada en iTunes")
                time.sleep(0.4)

    print(f"\nResumen: {scanned} MP3 revisados, {missing} sin carátula, {updated} actualizados.")
    if not apply_changes:
        print("Para descargar e incrustar las carátulas, ejecuta: python fetch_covers.py --apply")


if __name__ == "__main__":
    main()
