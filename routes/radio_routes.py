import time
import requests
from flask import Blueprint, render_template, request, redirect, url_for, jsonify
from database import get_db_connection
from services.utils import get_itunes_preview
from services.navidrome import (
    search_in_navidrome,
    get_target_playlist_id,
    get_playlist_track_ids,
    add_song_to_playlist,
    remove_song_from_playlist,
    star_song_in_navidrome,
    get_playlist_duplicates,
    remove_song_duplicates,
    remove_all_duplicates_from_playlist,
    get_navidrome_params,
    NAVIDROME_URL,
    invalidate_duplicates_cache
)
from services.lidarr import (
    request_lidarr_song,
    get_live_download_status,
    start_batch_request_lidarr,
    get_lidarr_batch_status
)
from services.youtube_dl import download_song_youtube
from services.auditor import (
    audit_library,
    sync_aceptadas_to_libreria,
    sync_playlist_faltantes
)
from services.qbit_service import force_start_and_reannounce_torrents
from services.version_detector import enrich_songs_with_version_info, detect_song_version

radio_bp = Blueprint('radio_bp', __name__)

def ajax_response(success=True):
    return jsonify({"success": success})

@radio_bp.route('/')
def index():
    tab = request.args.get('tab', 'pendientes')
    page = int(request.args.get('page', 1))
    radio = request.args.get('radio', '').strip()
    artist = request.args.get('artist', '').strip()
    version_filter = request.args.get('version', 'todas').strip()
    per_page = 30
    offset = (page - 1) * per_page
    
    version_sql_pattern = r'(\([^)]*(remix|rmx|mix|radio edit|club mix|extended|acoustic|live|en vivo|en directo|cover|versio|edit)[^)]*\)|[-/][ ]*(.*(remix|rmx|radio edit|club mix|acoustic|live|cover|versio)))'
    
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    
    # Obtener totales para los contadores de las pestañas
    cursor.execute("SELECT COUNT(*) as c FROM canciones_descubiertas WHERE estado = 'pendiente'")
    count_pendientes = cursor.fetchone()['c']
    
    cursor.execute("SELECT COUNT(*) as c FROM canciones_descubiertas WHERE estado = 'aceptada'")
    count_aceptadas = cursor.fetchone()['c']

    cursor.execute("SELECT COUNT(*) as c FROM canciones_descubiertas WHERE estado = 'rechazada'")
    count_rechazadas = cursor.fetchone()['c']
    
    cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE en_playlist = FALSE AND ignorar_playlist = FALSE")
    count_sin_playlist = cursor.fetchone()['c']
    
    cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE estado_archivo != 'ok'")
    count_rotas = cursor.fetchone()['c']
    
    cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE estado_archivo = 'renombrada'")
    count_renombradas = cursor.fetchone()['c']
    
    cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE estado_archivo = 'desaparecida'")
    count_desaparecidas = cursor.fetchone()['c']

    # Detección de canciones duplicadas en la playlist objetivo
    dup_info = get_playlist_duplicates()
    count_duplicados = dup_info['total_duplicates']
    total_redundant = dup_info['total_redundant']
    playlist_name = dup_info['playlist_name']

    # Emisoras y artistas disponibles para filtros en pendientes y rechazadas
    available_radios = []
    available_artists = []
    
    if tab in ['pendientes', 'rechazadas']:
        status_filter = 'pendiente' if tab == 'pendientes' else 'rechazada'
        cursor.execute(f"""
            SELECT station, COUNT(*) as count 
            FROM canciones_descubiertas 
            WHERE estado = '{status_filter}' AND station IS NOT NULL AND station != '' 
            GROUP BY station 
            ORDER BY station ASC
        """)
        available_radios = cursor.fetchall()

        cursor.execute(f"""
            SELECT artist, COUNT(*) as count 
            FROM canciones_descubiertas 
            WHERE estado = '{status_filter}' AND artist IS NOT NULL AND artist != '' 
            GROUP BY artist 
            ORDER BY artist ASC
        """)
        available_artists = cursor.fetchall()
    
    # Obtener los datos de la pestaña actual paginados
    data = []
    total_items = 0
    filtro = request.args.get('filtro', 'todas')
    
    if tab == 'pendientes':
        where_clauses = ["estado = 'pendiente'"]
        params = []
        if radio and radio != 'todas':
            where_clauses.append("station = %s")
            params.append(radio)
        if artist and artist != 'todos':
            where_clauses.append("artist = %s")
            params.append(artist)
        if version_filter == 'originales':
            where_clauses.append(f"title NOT REGEXP '{version_sql_pattern}'")
        elif version_filter == 'versiones':
            where_clauses.append(f"title REGEXP '{version_sql_pattern}'")
            
        where_sql = " AND ".join(where_clauses)
        cursor.execute(f"SELECT COUNT(*) as c FROM canciones_descubiertas WHERE {where_sql}", tuple(params))
        total_items = cursor.fetchone()['c']
        
        # Agrupar por artista y ordenar de mayor cantidad de canciones pendientes a menor
        query = f"""
            SELECT *, COUNT(*) OVER (PARTITION BY artist) as artist_count
            FROM canciones_descubiertas 
            WHERE {where_sql} 
            ORDER BY artist_count DESC, artist ASC, discovered_at DESC, id DESC 
            LIMIT %s OFFSET %s
        """
        cursor.execute(query, tuple(params + [per_page, offset]))
        data = cursor.fetchall()

    elif tab == 'rechazadas':
        where_clauses = ["estado = 'rechazada'"]
        params = []
        if radio and radio != 'todas':
            where_clauses.append("station = %s")
            params.append(radio)
        if artist and artist != 'todos':
            where_clauses.append("artist = %s")
            params.append(artist)
        if version_filter == 'originales':
            where_clauses.append(f"title NOT REGEXP '{version_sql_pattern}'")
        elif version_filter == 'versiones':
            where_clauses.append(f"title REGEXP '{version_sql_pattern}'")
            
        where_sql = " AND ".join(where_clauses)
        cursor.execute(f"SELECT COUNT(*) as c FROM canciones_descubiertas WHERE {where_sql}", tuple(params))
        total_items = cursor.fetchone()['c']
        
        cursor.execute(f"SELECT * FROM canciones_descubiertas WHERE {where_sql} ORDER BY updated_at DESC, id DESC LIMIT %s OFFSET %s", tuple(params + [per_page, offset]))
        data = cursor.fetchall()

    elif tab == 'descargar':
        total_items = count_aceptadas
        cursor.execute("SELECT * FROM canciones_descubiertas WHERE estado = 'aceptada' ORDER BY discovered_at DESC LIMIT %s OFFSET %s", (per_page, offset))
        data = cursor.fetchall()
    elif tab == 'playlist':
        total_items = count_sin_playlist
        cursor.execute("SELECT * FROM canciones_libreria WHERE en_playlist = FALSE AND ignorar_playlist = FALSE ORDER BY added_at DESC LIMIT %s OFFSET %s", (per_page, offset))
        data = cursor.fetchall()
        try:
            pl_id = get_target_playlist_id()
            if pl_id and data:
                r_pl = requests.get(f"{NAVIDROME_URL}/rest/getPlaylist.view", params=get_navidrome_params({'id': pl_id}), timeout=10)
                pl_entries = r_pl.json().get('subsonic-response', {}).get('playlist', {}).get('entry', [])
                in_pl_map = {}
                for pe in pl_entries:
                    k = (clean_text(pe.get('artist', '')), clean_text(pe.get('title', '')))
                    if k not in in_pl_map:
                        in_pl_map[k] = pe.get('path') or pe.get('title') or ''
                for song in data:
                    k = (clean_text(song.get('artist', '')), clean_text(song.get('title', '')))
                    if k in in_pl_map:
                        song['ya_en_playlist_duplicado'] = True
                        song['playlist_match_path'] = in_pl_map[k]
        except Exception as e:
            print(f"Error comprobando duplicados en Falta Playlist: {e}")
    elif tab == 'rotas':
        if filtro == 'desaparecidas':
            cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE estado_archivo = 'desaparecida'")
            total_items = cursor.fetchone()['c']
            cursor.execute("SELECT * FROM canciones_libreria WHERE estado_archivo = 'desaparecida' ORDER BY en_playlist DESC, id DESC LIMIT %s OFFSET %s", (per_page, offset))
        elif filtro == 'renombradas':
            cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE estado_archivo = 'renombrada'")
            total_items = cursor.fetchone()['c']
            cursor.execute("SELECT * FROM canciones_libreria WHERE estado_archivo = 'renombrada' ORDER BY id DESC LIMIT %s OFFSET %s", (per_page, offset))
        else:
            cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE estado_archivo != 'ok'")
            total_items = cursor.fetchone()['c']
            cursor.execute("SELECT * FROM canciones_libreria WHERE estado_archivo != 'ok' ORDER BY FIELD(estado_archivo, 'renombrada', 'desaparecida'), en_playlist DESC, id DESC LIMIT %s OFFSET %s", (per_page, offset))
        data = cursor.fetchall()
    elif tab == 'duplicados':
        total_items = count_duplicados
        data = dup_info['duplicates'][offset:offset + per_page]
    elif tab == 'aceptadas':
        q = request.args.get('q', '').strip()
        if q:
            like_q = f"%{q}%"
            cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria WHERE artist LIKE %s OR title LIKE %s", (like_q, like_q))
            total_items = cursor.fetchone()['c']
            cursor.execute("SELECT * FROM canciones_libreria WHERE artist LIKE %s OR title LIKE %s ORDER BY added_at DESC LIMIT %s OFFSET %s", (like_q, like_q, per_page, offset))
        else:
            cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria")
            total_items = cursor.fetchone()['c']
            cursor.execute("SELECT * FROM canciones_libreria ORDER BY added_at DESC LIMIT %s OFFSET %s", (per_page, offset))
        data = cursor.fetchall()
        
    cursor.execute("SELECT COUNT(*) as c FROM canciones_libreria")
    count_aceptadas_libreria = cursor.fetchone()['c']
    q_param = request.args.get('q', '').strip()
        
    data = enrich_songs_with_version_info(data, conn)
    conn.close()
    
    total_pages = (total_items + per_page - 1) // per_page
    
    return render_template('index.html', 
                           data=data, 
                           tab=tab, 
                           page=page, 
                           total_pages=total_pages,
                           filtro=filtro,
                           selected_radio=radio,
                           selected_artist=artist,
                           selected_version=version_filter,
                           available_radios=available_radios,
                           available_artists=available_artists,
                           total_redundant=total_redundant,
                           playlist_name=playlist_name,
                           q=q_param,
                           counts={
                               'pendientes': count_pendientes, 
                               'descargar': count_aceptadas,
                               'aceptadas': count_aceptadas_libreria, 
                               'rechazadas': count_rechazadas,
                               'playlist': count_sin_playlist,
                               'rotas': count_rotas,
                               'renombradas': count_renombradas,
                               'desaparecidas': count_desaparecidas,
                               'duplicados': count_duplicados
                           })

@radio_bp.route('/force_sync')
def force_sync():
    sync_aceptadas_to_libreria()
    sync_playlist_faltantes()
    return redirect(url_for('.index', tab=request.args.get('tab', 'descargar')))

@radio_bp.route('/add_manual', methods=['POST'])
def add_manual():
    artist = request.form.get('artist')
    title = request.form.get('title')
    if artist and title:
        preview = get_itunes_preview(title, artist)
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO canciones_descubiertas (artist, title, station, estado, preview_url) VALUES (%s, %s, %s, 'aceptada', %s)",
                (artist, title, 'Manual', preview)
            )
            conn.commit()
            conn.close()
        except:
            pass
    return redirect(url_for('.index', tab='descargar'))

@radio_bp.route('/change_status/<int:song_id>/<status>')
def change_status(song_id, status):
    if status in ['aceptada', 'rechazada', 'pendiente']:
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            cursor.execute("UPDATE canciones_descubiertas SET estado = %s, updated_at = NOW() WHERE id = %s", (status, song_id))
            conn.commit()
            conn.close()
        except:
            pass
    if request.args.get('ajax'):
        return ajax_response()
    return redirect(url_for('.index', tab=request.args.get('tab', 'pendientes')))

@radio_bp.route('/accept_original/<int:song_id>')
def accept_original(song_id):
    clean_title = ""
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, artist, title FROM canciones_descubiertas WHERE id = %s", (song_id,))
        song = cursor.fetchone()
        if song:
            _, _, clean_title = detect_song_version(song['title'])
            if not clean_title:
                clean_title = song['title']
            cursor.execute("""
                UPDATE canciones_descubiertas 
                SET title = %s, estado = 'aceptada', updated_at = CURRENT_TIMESTAMP 
                WHERE id = %s
            """, (clean_title, song_id))
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error aceptando versión original: {e}")
    if request.args.get('ajax'):
        return jsonify({"success": True, "original_title": clean_title})
    return redirect(url_for('.index', tab=request.args.get('tab', 'pendientes')))

@radio_bp.route('/send_lidarr/<int:song_id>')
def send_lidarr(song_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT title, artist FROM canciones_descubiertas WHERE id = %s", (song_id,))
        row = cursor.fetchone()
        
        if row:
            success, msg = request_lidarr_song(row['artist'], row['title'])
            if success:
                cursor.execute("UPDATE canciones_descubiertas SET lidarr_status = 'enviado' WHERE id = %s", (song_id,))
                conn.commit()
            conn.close()
            if request.args.get('ajax'):
                return jsonify({"success": success, "message": msg})
            return redirect(url_for('.index', tab='descargar'))
    except Exception as e:
        pass
        
    if request.args.get('ajax'):
        return jsonify({"success": False, "message": "Error interno"})
    return redirect(url_for('.index', tab='descargar'))

@radio_bp.route('/download_all_yt_pending')
def download_all_yt_pending():
    def _batch_yt_worker():
        try:
            conn = get_db_connection()
            cursor = conn.cursor(dictionary=True)
            cursor.execute("SELECT id, title, artist FROM canciones_descubiertas WHERE estado = 'aceptada' AND (lidarr_status IS NULL OR lidarr_status != 'descargado_yt') ORDER BY id DESC")
            rows = cursor.fetchall()
            conn.close()
            for r in rows:
                download_song_youtube(r['artist'], r['title'], song_id=r['id'])
                time.sleep(3)
        except Exception as e:
            print(f"Error en descarga masiva YT: {e}")

    import threading
    threading.Thread(target=_batch_yt_worker, daemon=True).start()
    return redirect(url_for('.index', tab='descargar'))

@radio_bp.route('/remove_accepted/<int:song_id>')
def remove_accepted(song_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, title, artist, navidrome_id FROM canciones_libreria WHERE id = %s", (song_id,))
        row = cursor.fetchone()
        if row:
            nav_id = row.get('navidrome_id')
            pl_id = get_target_playlist_id()
            if pl_id and nav_id:
                try:
                    r_pl = requests.get(f"{NAVIDROME_URL}/rest/getPlaylist.view", params=get_navidrome_params({'id': pl_id}), timeout=10)
                    entries = r_pl.json().get('subsonic-response', {}).get('playlist', {}).get('entry', [])
                    idxs = [i for i, e in enumerate(entries) if e.get('id') == nav_id]
                    if idxs:
                        del_data = list(get_navidrome_params({'playlistId': pl_id}).items())
                        for idx in sorted(idxs, reverse=True):
                            del_data.append(('songIndexToRemove', idx))
                        requests.post(f"{NAVIDROME_URL}/rest/updatePlaylist.view", data=del_data, timeout=10)
                except Exception as e:
                    print(f"Error quitando de playlist Navidrome: {e}")

            cursor.execute("DELETE FROM canciones_libreria WHERE id = %s", (song_id,))
            cursor.execute(
                "UPDATE canciones_descubiertas SET estado = 'rechazada' WHERE LOWER(TRIM(artist)) = LOWER(TRIM(%s)) AND LOWER(TRIM(title)) = LOWER(TRIM(%s))",
                (row['artist'], row['title'])
            )
            conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error en /remove_accepted/{song_id}: {e}")
    if request.args.get('ajax'):
        return jsonify({"success": True})
    return redirect(url_for('.index', tab='aceptadas'))

@radio_bp.route('/ignore_all_playlist_duplicates')
def ignore_all_playlist_duplicates():
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, title, artist FROM canciones_libreria WHERE en_playlist = FALSE AND ignorar_playlist = FALSE")
        faltan = cursor.fetchall()

        pl_id = get_target_playlist_id()
        if pl_id and faltan:
            r_pl = requests.get(f"{NAVIDROME_URL}/rest/getPlaylist.view", params=get_navidrome_params({'id': pl_id}), timeout=15)
            pl_entries = r_pl.json().get('subsonic-response', {}).get('playlist', {}).get('entry', [])
            in_pl_keys = {(clean_text(pe.get('artist', '')), clean_text(pe.get('title', ''))) for pe in pl_entries}

            dup_ids = [
                row['id'] for row in faltan
                if (clean_text(row.get('artist', '')), clean_text(row.get('title', ''))) in in_pl_keys
            ]
            if dup_ids:
                placeholders = ','.join(['%s'] * len(dup_ids))
                cursor.execute(f"UPDATE canciones_libreria SET ignorar_playlist = TRUE WHERE id IN ({placeholders})", tuple(dup_ids))
                conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error omitiendo duplicados de Falta Playlist: {e}")
    return redirect(url_for('.index', tab='playlist'))

@radio_bp.route('/download_yt/<int:song_id>')
def download_yt(song_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT title, artist FROM canciones_descubiertas WHERE id = %s", (song_id,))
        row = cursor.fetchone()
        conn.close()

        if row:
            success, msg = download_song_youtube(row['artist'], row['title'], song_id=song_id)
            if request.args.get('ajax'):
                return jsonify({"success": success, "message": msg})
            return redirect(url_for('.index', tab='descargar'))
    except Exception as e:
        print(f"Error en /download_yt/{song_id}: {e}")

    if request.args.get('ajax'):
        return jsonify({"success": False, "message": "Error interno"})
    return redirect(url_for('.index', tab='descargar'))

@radio_bp.route('/send_all_lidarr', methods=['GET', 'POST'])
def send_all_lidarr():
    success, msg = start_batch_request_lidarr()
    if request.args.get('ajax') or request.method == 'POST':
        return jsonify({"success": success, "message": msg})
    return redirect(url_for('.index', tab='descargar'))

@radio_bp.route('/send_all_lidarr_status')
def send_all_lidarr_status():
    return jsonify(get_lidarr_batch_status())

@radio_bp.route('/api/qbit/force-refresh', methods=['POST'])
def api_qbit_force_refresh():
    target = 'unfinished'
    if request.is_json and request.json:
        target = request.json.get('target', 'unfinished')
    result = force_start_and_reannounce_torrents(target=target)
    return jsonify(result)

@radio_bp.route('/live_status/<int:song_id>')
def live_status(song_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT title, artist FROM canciones_descubiertas WHERE id = %s", (song_id,))
        row = cursor.fetchone()
        conn.close()
        if not row:
            return jsonify({"status_text": "Error"})
        
        status_info = get_live_download_status(row['artist'])
        return jsonify(status_info)
    except Exception as e:
        return jsonify({"status_text": "✗ Error conectando a Qbit/Lidarr", "color": "#dc3545"})

@radio_bp.route('/delete/<int:song_id>')
def delete_song(song_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM canciones_descubiertas WHERE id = %s", (song_id,))
        conn.commit()
        conn.close()
    except:
        pass
    if request.args.get('ajax'):
        return ajax_response()
    return redirect(url_for('.index', tab=request.args.get('tab', 'descargar')))

@radio_bp.route('/ignore_playlist/<int:db_id>')
def ignore_playlist(db_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("UPDATE canciones_libreria SET ignorar_playlist = TRUE WHERE id = %s", (db_id,))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error omitiendo playlist: {e}")
    if request.args.get('ajax'):
        return ajax_response()
    return redirect(url_for('.index', tab='playlist'))

@radio_bp.route('/add_to_navidrome_playlist/<int:db_id>')
def add_to_navidrome_playlist_route(db_id):
    success = False
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT title, artist, navidrome_id FROM canciones_libreria WHERE id = %s", (db_id,))
        row = cursor.fetchone()
        
        if row:
            nav_id = row['navidrome_id']
            if not nav_id:
                in_nav, nav_id = search_in_navidrome(row['title'], row['artist'])
                if nav_id:
                    cursor.execute("UPDATE canciones_libreria SET navidrome_id = %s WHERE id = %s", (nav_id, db_id))
                    conn.commit()
            
            if nav_id:
                playlist_id = get_target_playlist_id()
                if playlist_id:
                    current_tracks = get_playlist_track_ids(playlist_id)
                    if nav_id in current_tracks:
                        success = True
                    else:
                        success = add_song_to_playlist(playlist_id, nav_id)
                
                star_song_in_navidrome(nav_id)
                
                if success:
                    cursor.execute("UPDATE canciones_libreria SET en_playlist = TRUE WHERE id = %s", (db_id,))
                    conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error añadiendo a playlist/favoritos: {e}")
        
    if request.args.get('ajax'):
        return ajax_response(success)
    return redirect(url_for('.index', tab='playlist'))

@radio_bp.route('/add_all_missing_to_playlist')
def add_all_missing_to_playlist():
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, title, artist, navidrome_id FROM canciones_libreria WHERE en_playlist = FALSE AND ignorar_playlist = FALSE")
        rows = cursor.fetchall()
        
        pid = get_target_playlist_id()
        if not pid or not rows:
            conn.close()
            return redirect(url_for('.index', tab='playlist'))
            
        current_tracks = get_playlist_track_ids(pid)
        ids_to_add = []
        db_ids_to_update = []
        
        for r in rows:
            nid = r.get('navidrome_id')
            if not nid:
                in_nav, nid = search_in_navidrome(r['title'], r['artist'])
                if nid:
                    cursor.execute("UPDATE canciones_libreria SET navidrome_id = %s WHERE id = %s", (nid, r['id']))
            if nid:
                if nid not in current_tracks:
                    ids_to_add.append(nid)
                    current_tracks.add(nid)
                db_ids_to_update.append(r['id'])
                
        # Añadir por lotes a Navidrome
        if ids_to_add:
            chunk_size = 50
            for i in range(0, len(ids_to_add), chunk_size):
                chunk = ids_to_add[i:i + chunk_size]
                post_data = list(get_navidrome_params({'playlistId': pid}).items())
                for nid in chunk:
                    post_data.append(('songIdToAdd', nid))
                requests.post(f"{NAVIDROME_URL}/rest/updatePlaylist.view", data=post_data, timeout=15)
                time.sleep(0.05)
                
        if db_ids_to_update:
            format_strings = ','.join(['%s'] * len(db_ids_to_update))
            cursor.execute(f"UPDATE canciones_libreria SET en_playlist = TRUE WHERE id IN ({format_strings})", tuple(db_ids_to_update))
            conn.commit()
            
        conn.close()
        invalidate_duplicates_cache()
    except Exception as e:
        print(f"Error add_all_missing_to_playlist: {e}")
        
    return redirect(url_for('.index', tab='playlist'))

@radio_bp.route('/run_audit')
def run_audit():
    audit_library()
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/fix_renamed/<int:db_id>')
def fix_renamed(db_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, title, artist, navidrome_id, nuevo_navidrome_id, nuevo_titulo, nuevo_artista, en_playlist FROM canciones_libreria WHERE id = %s", (db_id,))
        row = cursor.fetchone()
        
        if row and row['nuevo_navidrome_id']:
            new_id = row['nuevo_navidrome_id']
            old_id = row['navidrome_id']
            playlist_id = get_target_playlist_id()
            
            # Si estaba en playlist o debía estar, actualizamos en Navidrome
            if row['en_playlist'] and playlist_id:
                if old_id:
                    remove_song_from_playlist(playlist_id, old_id)
                add_song_to_playlist(playlist_id, new_id)
                star_song_in_navidrome(new_id)
            
            new_title = row['nuevo_titulo'] or row['title']
            new_artist = row['nuevo_artista'] or row['artist']
            
            cursor.execute("""
                UPDATE canciones_libreria 
                SET navidrome_id = %s,
                    title = %s,
                    artist = %s,
                    estado_archivo = 'ok',
                    nuevo_navidrome_id = NULL,
                    nuevo_titulo = NULL,
                    nuevo_artista = NULL
                WHERE id = %s
            """, (new_id, new_title, new_artist, db_id))
            conn.commit()
            
        conn.close()
        if request.args.get('ajax'):
            return ajax_response(True)
    except Exception as e:
        print(f"Error reparando canción renombrada: {e}")
        if request.args.get('ajax'):
            return jsonify({"success": False, "message": str(e)})
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/fix_all_renamed')
def fix_all_renamed():
    count_repaired = 0
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, title, artist, navidrome_id, nuevo_navidrome_id, nuevo_titulo, nuevo_artista, en_playlist FROM canciones_libreria WHERE estado_archivo = 'renombrada'")
        rows = cursor.fetchall()
        playlist_id = get_target_playlist_id()
        
        for row in rows:
            if row['nuevo_navidrome_id']:
                new_id = row['nuevo_navidrome_id']
                old_id = row['navidrome_id']
                if row['en_playlist'] and playlist_id:
                    if old_id:
                        remove_song_from_playlist(playlist_id, old_id)
                    add_song_to_playlist(playlist_id, new_id)
                    star_song_in_navidrome(new_id)
                
                new_title = row['nuevo_titulo'] or row['title']
                new_artist = row['nuevo_artista'] or row['artist']
                cursor.execute("""
                    UPDATE canciones_libreria 
                    SET navidrome_id = %s, title = %s, artist = %s, estado_archivo = 'ok',
                        nuevo_navidrome_id = NULL, nuevo_titulo = NULL, nuevo_artista = NULL
                    WHERE id = %s
                """, (new_id, new_title, new_artist, row['id']))
                count_repaired += 1
                
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error reparando todas: {e}")
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/remove_from_playlist/<int:db_id>')
def remove_from_playlist_route(db_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, navidrome_id, nuevo_navidrome_id FROM canciones_libreria WHERE id = %s", (db_id,))
        row = cursor.fetchone()
        if row:
            playlist_id = get_target_playlist_id()
            if playlist_id:
                if row['navidrome_id']:
                    remove_song_from_playlist(playlist_id, row['navidrome_id'])
                if row['nuevo_navidrome_id']:
                    remove_song_from_playlist(playlist_id, row['nuevo_navidrome_id'])
            
            cursor.execute("UPDATE canciones_libreria SET en_playlist = FALSE WHERE id = %s", (db_id,))
            conn.commit()
        conn.close()
        if request.args.get('ajax'):
            return ajax_response(True)
    except Exception as e:
        print(f"Error quitando de playlist: {e}")
        if request.args.get('ajax'):
            return jsonify({"success": False, "message": str(e)})
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/clean_all_orphans_playlist')
def clean_all_orphans_playlist():
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, navidrome_id FROM canciones_libreria WHERE estado_archivo = 'desaparecida' AND en_playlist = TRUE")
        rows = cursor.fetchall()
        playlist_id = get_target_playlist_id()
        for r in rows:
            if playlist_id and r['navidrome_id']:
                remove_song_from_playlist(playlist_id, r['navidrome_id'])
            cursor.execute("UPDATE canciones_libreria SET en_playlist = FALSE WHERE id = %s", (r['id'],))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"Error limpiando huérfanas de playlist: {e}")
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/delete_libreria/<int:db_id>')
def delete_libreria(db_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, navidrome_id, en_playlist FROM canciones_libreria WHERE id = %s", (db_id,))
        row = cursor.fetchone()
        if row:
            if row['en_playlist'] and row['navidrome_id']:
                playlist_id = get_target_playlist_id()
                if playlist_id:
                    remove_song_from_playlist(playlist_id, row['navidrome_id'])
            cursor.execute("DELETE FROM canciones_libreria WHERE id = %s", (db_id,))
            conn.commit()
        conn.close()
        if request.args.get('ajax'):
            return ajax_response(True)
    except Exception as e:
        print(f"Error borrando de BD: {e}")
        if request.args.get('ajax'):
            return jsonify({"success": False, "message": str(e)})
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/redownload_song/<int:db_id>', methods=['GET', 'POST'])
def redownload_song(db_id):
    try:
        conn = get_db_connection()
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT id, title, artist, navidrome_id, preview_url, en_playlist FROM canciones_libreria WHERE id = %s", (db_id,))
        row = cursor.fetchone()
        
        if row:
            target_artist = request.form.get('artist') or row['artist']
            target_title = request.form.get('title') or row['title']
            
            # Quitar de playlist en Navidrome si estaba
            playlist_id = get_target_playlist_id()
            if playlist_id and row['navidrome_id'] and row['en_playlist']:
                remove_song_from_playlist(playlist_id, row['navidrome_id'])
            
            # Borrar de canciones_libreria
            cursor.execute("DELETE FROM canciones_libreria WHERE id = %s", (db_id,))
            
            # Insertar en canciones_descubiertas como 'aceptada'
            preview = row['preview_url'] or get_itunes_preview(target_title, target_artist)
            cursor.execute("""
                INSERT INTO canciones_descubiertas (artist, title, station, estado, preview_url, lidarr_status)
                VALUES (%s, %s, 'Re-descarga', 'aceptada', %s, 'enviado')
                ON DUPLICATE KEY UPDATE estado = 'aceptada', lidarr_status = 'enviado', preview_url = VALUES(preview_url)
            """, (target_artist, target_title, preview))
            conn.commit()
            conn.close()
            
            # Lanzar petición a Lidarr
            success, msg = request_lidarr_song(target_artist, target_title)
            
            if request.args.get('ajax'):
                return jsonify({"success": True, "message": f"Enviada a Lidarr: {msg}"})
            return redirect(url_for('.index', tab='descargar'))
            
        conn.close()
    except Exception as e:
        print(f"Error re-descargando canción: {e}")
        if request.args.get('ajax'):
            return jsonify({"success": False, "message": str(e)})
    return redirect(url_for('.index', tab='rotas'))

@radio_bp.route('/api/playlist/remove_song_duplicates', methods=['POST'])
def api_remove_song_duplicates():
    data = request.get_json(silent=True) or request.form
    artist = data.get('artist', '').strip()
    title = data.get('title', '').strip()
    if not artist or not title:
        return jsonify({"success": False, "error": "Faltan parámetros artist o title"}), 400
    try:
        res = remove_song_duplicates(artist, title)
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@radio_bp.route('/api/playlist/remove_all_duplicates', methods=['POST'])
def api_remove_all_duplicates():
    try:
        res = remove_all_duplicates_from_playlist()
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500

@radio_bp.route('/api/telegram/test', methods=['POST', 'GET'])
def api_telegram_test():
    from services.telegram_service import send_telegram_notification
    success, msg = send_telegram_notification(
        "Prueba de Notificación NaviRadio",
        "🎉 ¡El bot de Telegram está correctamente conectado con tu grupo y tema!",
        emoji="🤖"
    )
    if request.is_json or request.args.get('format') == 'json' or request.method == 'POST':
        return jsonify({"success": success, "message": msg})
    return f"""
    <html>
    <head><title>Prueba de Telegram</title><meta charset='utf-8'></head>
    <body style="font-family: sans-serif; background: #0a0f1d; color: white; padding: 40px; text-align: center;">
        <div style="max-width: 500px; margin: 0 auto; background: #182238; border: 1px solid rgba(255,255,255,0.1); border-radius: 14px; padding: 30px;">
            <h2 style="color: {'#22c55e' if success else '#ef4444'};">{'✅ ¡Éxito!' if success else '⚠️ Aviso de Telegram'}</h2>
            <p style="font-size: 1.1em; line-height: 1.6;">{msg}</p>
            <a href="/?tab=descargar" style="display: inline-block; margin-top: 20px; padding: 10px 20px; background: #38bdf8; color: #0a0f1d; font-weight: bold; text-decoration: none; border-radius: 8px;">⬅ Volver al Panel</a>
        </div>
    </body>
    </html>
    """

@radio_bp.route('/api/playlists/sync_smart_playlists', methods=['POST'])
def api_sync_smart_playlists():
    from services.smart_playlists import sync_all_smart_playlists
    try:
        res = sync_all_smart_playlists()
        return jsonify(res)
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500
