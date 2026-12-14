import os
import time
import threading
import requests
import yt_dlp
from database import get_db_connection
from services.navidrome import get_navidrome_params, NAVIDROME_URL

METUBE_URL = os.environ.get("METUBE_URL", "http://192.168.100.40:8081").rstrip("/")
METUBE_MOVER_URL = os.environ.get("METUBE_MOVER_URL", "http://192.168.100.40:5005").rstrip("/")


def _is_done_in_metube(video_url: str) -> bool:
    """Comprueba en /history de MeTube si la descarga ya terminó por completo."""
    if not video_url:
        return True
    try:
        r = requests.get(f"{METUBE_URL}/history", timeout=8)
        if r.status_code == 200:
            done_list = r.json().get("done") or []
            return any(item.get("url") == video_url or item.get("id") == video_url for item in done_list)
    except Exception:
        pass
    return False


def _move_and_scan_async(song_query: str, video_url: str = None):
    """Espera a que MeTube termine por completo, llama a la API mover en la Pi, limpia historial de MeTube y escanea Navidrome."""
    # Esperar hasta 3 minutos a que aparezca en 'done' de MeTube
    for _ in range(36):
        time.sleep(5)
        if _is_done_in_metube(video_url):
            time.sleep(3)  # margen extra para asegurar cierre de escritura en disco
            break
    else:
        print(f"[MeTubeMover] Tiempo agotado esperando a MeTube para '{song_query}'")
        return

    for _ in range(4):
        try:
            r = requests.post(f"{METUBE_MOVER_URL}/move", json={"song": song_query}, timeout=10)
            if r.status_code == 200 and r.json().get("success"):
                print(f"[MeTubeMover] Movida al NAS: {r.json().get('moved')}")
                if video_url:
                    try:
                        requests.post(
                            f"{METUBE_URL}/delete",
                            json={"ids": [video_url], "where": "done"},
                            timeout=8,
                        )
                    except Exception:
                        pass
                try:
                    requests.get(f"{NAVIDROME_URL}/rest/startScan.view", params=get_navidrome_params(), timeout=8)
                except Exception:
                    pass
                return
        except Exception as e:
            print(f"[MeTubeMover] Reintentando mover '{song_query}': {e}")
        time.sleep(3)


def _find_youtube_url(artist: str, title: str):
    """Busca en YouTube priorizando vídeos con duración normal de canción (90s - 600s)."""
    search_query = f"ytsearch5:{artist} {title} audio"
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'extract_flat': True,
        'noplaylist': True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(search_query, download=False)
        entries = info.get('entries') or []
        if not entries:
            return None, None

        chosen = None
        for e in entries:
            dur = e.get('duration') or 0
            if 90 <= dur <= 600:
                chosen = e
                break

        if not chosen:
            for e in entries:
                if (e.get('duration') or 0) >= 60:
                    chosen = e
                    break

        if not chosen:
            chosen = entries[0]

        video_url = chosen.get('url') or chosen.get('webpage_url')
        if video_url and not video_url.startswith('http'):
            video_url = f"https://www.youtube.com/watch?v={video_url}"
        return video_url, chosen.get('title')


def download_song_youtube(artist: str, title: str, song_id: int = None):
    """Busca la canción en YouTube y la envía a MeTube para descargarla en MP3."""
    try:
        video_url, yt_title = _find_youtube_url(artist, title)
        if not video_url:
            return False, "No se encontró ningún resultado en YouTube"

        payload = {
            "url": video_url,
            "quality": "best",
            "format": "mp3",
            "auto_start": True,
        }
        res = requests.post(f"{METUBE_URL}/add", json=payload, timeout=15)
        if res.status_code != 200:
            return False, f"Error de MeTube ({res.status_code}): {res.text[:120]}"

        data = res.json()
        if data.get("status") != "ok":
            return False, f"MeTube rechazó la descarga: {data}"

        if song_id is not None:
            try:
                conn = get_db_connection()
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE canciones_descubiertas SET lidarr_status = 'descargado_yt' WHERE id = %s",
                    (song_id,)
                )
                conn.commit()
                conn.close()
            except Exception as db_err:
                print(f"[MeTube] Error actualizando BD para {song_id}: {db_err}")

        threading.Thread(target=_move_and_scan_async, args=(f"{artist} {title}", video_url), daemon=True).start()
        return True, f"Enviada a MeTube: {yt_title or video_url}"
    except Exception as e:
        print(f"[MeTube] Error enviando '{artist} - {title}': {e}")
        return False, str(e)
