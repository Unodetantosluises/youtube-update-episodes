import datetime
import json
import os
import sys
from collections import Counter

from ytmusicapi import YTMusic

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BROWSER_FILE = os.path.join(BASE_DIR, 'browser.json')
CONFIG_FILE = os.path.join(BASE_DIR, 'config.json')
STATUS_LOG = os.path.join(BASE_DIR, 'status.log')
STATS_DIR = os.path.join(BASE_DIR, 'stats')

TRACKS_PER_EPISODE = 5

AUTH_HELP = """
❌ YouTube Music rechazó las credenciales de browser.json (lo más probable: la sesión/cookies expiraron).

Cómo regenerarlo para que dure:
  1. Abre una ventana de incógnito/privada e inicia sesión en https://music.youtube.com
  2. F12 > pestaña Network > filtra por "browse" > abre una petición POST con status 200
  3. Copia los "Request headers" (desde "accept: */*" hasta el final)
  4. En la terminal ejecuta:  ytmusicapi browser   y pega los headers
  5. Cierra la ventana de incógnito SIN cerrar sesión (así el navegador no rota las cookies)
  6. Reemplaza el browser.json viejo por el nuevo
"""

def get_client():
    """Crea el cliente y verifica qe las credenciales funcinen ANTES de hacer nada mas."""
    if not os.path.exists(BROWSER_FILE):
        print(f"❌ No existe {BROWSER_FILE}.{AUTH_HELP}", file=sys.stderr)
        sys.exit(1)

    try:
        yt = YTMusic(BROWSER_FILE)
        # get_account_info() falla de inmediato si logged_in == 0
        account = yt.get_account_info()
        if not account or not account.get("accountName"):
            raise RuntimeError("YouTube Music devolvió una sesión anónima (logged_in=0).")
    except Exception as e:
        print(f"Detalle del error: {e!r}{AUTH_HELP}", file=sys.stderr)
        sys.exit(1)

    print("🔐 Credenciales de YouTube Music válidas.")
    return yt

def load_config():
    """Carga la configuración desde config.json y filtra podcasts ignorados."""
    with open(CONFIG_FILE, 'r', encoding='utf-8') as config_file:
        config = json.load(config_file)

    config["podcasts"] = [pod for pod in config["podcasts"] if not pod.get("ignore", False)]
    return config

def save_playlist_id(new_id):
    """Guarda el nuevo ID de playlist en config.json (leyendo el archivo original completo,
        para no perder los podcasts marcados con ignore)."""
    with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
        raw_config = json.load(f)

    raw_config['playlist']['id'] = new_id

    with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
        json.dump(raw_config, f, indent=2, ensure_ascii=False)

    print(f"💾 config.json actualizado con el nuevo ID de playlist: {new_id}")


def get_recent_episodes_from_podcast(yt, podcast_id, reverse=False):
    """Obtiene el videoId del episodio más reciente probando como Podcast y luego como Playlist."""
    clean_id = podcast_id.split('&')[0]
    if clean_id.startswith("VL"):
        clean_id = clean_id[2:]

    data = None
    items = []

    # 1. Intentamos obtenerlo como Podcast nativo de YouTube Music
    try:
        pod_query_id = clean_id[4:] if clean_id.startswith("MPSP") else clean_id
        data = yt.get_podcast(pod_query_id)
        items = data.get('episodes', [])
    except Exception as e:
        print(f"ℹ️ {clean_id}: no se pudo leer como podcast ({e!r}), reintentando...")
        try:
            if not clean_id.startswith("MPSP"):
                data = yt.get_podcast(f"MPSP{clean_id}")
                items = data.get('episodes', [])
        except Exception as e2:
            print(f"ℹ️ {clean_id}: tampoco con prefijo MPSP ({e2!r}).")

    # 2. Si no obtuvo episodios como Podcast, intentamos como Playlist estándar
    if not items:
        try:
            data = yt.get_playlist(clean_id, limit=10)
            items = data.get('tracks', [])
        except Exception as e:
            print(f"⚠️ Error al obtener episodios del podcast {clean_id}: {e!r}")
            return []

    podcast_name = data.get('title', clean_id) if data else clean_id

    if not items:
        print(f"⚠️ No se encontraron episodios para {podcast_name}.")
        return []

    valid_items = [item for item in items if item and item.get('videoId')]
    if not valid_items:
        print(f"⚠️ No se encontraron episodios válidos para {podcast_name}.")
        return []

    recent_episode = valid_items[-1] if reverse else valid_items[0]
    video_id = recent_episode['videoId']
    title = recent_episode.get('title', 'Sin título')

    print(f"🎧 Podcast: {podcast_name} | Episodio más reciente: {title}")
    return [video_id]


def get_favorite_tracks(yt, total_needed):
    """Obtiene canciones favoritas del historial o de 'Tus Me Gusta' con manejo de errores."""
    most_common = []

    try:
        print(f"🎵 Buscando {total_needed} canciones favoritas en tu historial...")
        history = yt.get_history()
        if history and isinstance(history, list):
            video_ids = [
                item['videoId'] for item in history
                if isinstance(item, dict) and item.get('videoId')
            ]
            most_common = [vid for vid, _ in Counter(video_ids).most_common(total_needed)]
    except Exception as e:
        print(f"ℹ️ No se pudo leer el historial ({e!r}). Intentando con 'Tus Me Gusta'...")

    if len(most_common) < total_needed:
        try:
            faltantes = total_needed - len(most_common)
            liked = yt.get_liked_songs(limit=faltantes + 20)
            tracks = liked.get('tracks', []) if isinstance(liked, dict) else []
            liked_ids = [
                t['videoId'] for t in tracks
                if isinstance(t, dict) and t.get('videoId') and t['videoId'] not in most_common
            ]
            most_common.extend(liked_ids[:faltantes])
        except Exception as e:
            print(f"⚠️ No se pudieron obtener 'Tus Me Gusta': {e!r}")

    print(f"✅ Se obtuvieron {len(most_common)} canciones para intercalar.")
    return most_common[:total_needed]


def build_ruta_diaria(episode_ids, track_ids, tracks_per_episode=TRACKS_PER_EPISODE):
    """Intercala episodios y canciones en un solo arreglo."""
    ruta_diaria = []
    track_index = 0
    total_tracks = len(track_ids)

    for episode in episode_ids:
        ruta_diaria.append(episode)
        for _ in range(tracks_per_episode):
            if track_index < total_tracks:
                ruta_diaria.append(track_ids[track_index])
                track_index += 1
            else:
                break

    return ruta_diaria


def update_playlist(yt, playlist_id, new_video_ids):
    """Vacía la playlist actual y añade los nuevos elementos.
    Si no tienes permiso de escritura sobre ella, crea una nueva UNA sola vez
    y guarda su ID en config.json para las siguientes ejecuciones."""
    clean_id = playlist_id.split('&')[0]
    clean_id = clean_id[2:] if clean_id.startswith("VL") else clean_id

    try:
        playlist = yt.get_playlist(clean_id, limit=None)
        current_tracks = playlist.get('tracks', []) if isinstance(playlist, dict) else []

        removable_tracks = [
            t for t in current_tracks
            if isinstance(t, dict) and t.get('videoId') and t.get('setVideoId')
        ]

        if removable_tracks:
            print(f"🚫 Eliminando {len(removable_tracks)} elementos anteriores de la playlist...")
            yt.remove_playlist_items(clean_id, removable_tracks)

        print(f"🔄 Añadiendo {len(new_video_ids)} elementos a la playlist...")
        response = yt.add_playlist_items(clean_id, new_video_ids, duplicates=True)

        if isinstance(response, dict) and "STATUS_FAILED" in str(response):
            raise Exception("Permiso denegado en esta playlist.")

        print("✅ ¡Playlist actualizada exitosamente!")

    except Exception as e:
        print(f"⚠️ No se pudo escribir en la playlist {clean_id} ({e!r}).")
        print("🛠️ Creando una nueva playlist 'Ruta Diaria' con tu cuenta...")
        try:
            nuevo_id = yt.create_playlist(
                title="Ruta Diaria",
                description="Mi Ruta Diaria automatizada con Podcasts y Música",
                video_ids=new_video_ids
            )
            if not isinstance(nuevo_id, str):
                raise Exception(f"Respuesta inesperada al crear la playlist: {nuevo_id}")

            print("🎉 Se creó y llenó tu nueva playlist.")
            save_playlist_id(nuevo_id)
        except Exception as create_err:
            print(f"❌ Error al crear la playlist: {create_err!r}", file=sys.stderr)
            sys.exit(1)


def save_weekly_stats_if_friday(yt):
    """Guarda el top de canciones del historial reciente en un .md si es viernes."""
    # Hora local (antes usabas UTC: un viernes por la noche en CDMX ya cuenta como sábado en UTC)
    today = datetime.datetime.now()

    if today.weekday() != 4:
        print("🗓️ Hoy no es viernes, omitiendo la recolección de estadísticas.")
        return False

    try:
        print("¡Es viernes! Recopilando tus canciones más recientes...")
        history = yt.get_history()
        if not history:
            return False

        date_str = today.strftime("%Y-%m-%d")
        os.makedirs(STATS_DIR, exist_ok=True)
        filename = os.path.join(STATS_DIR, f"top_40_{date_str}.md")

        seen = {}
        counts = Counter()
        for item in history:
            vid = item.get('videoId')
            if vid:
                counts[vid] += 1
                if vid not in seen:
                    seen[vid] = item

        top_40 = counts.most_common(40)

        with open(filename, 'w', encoding='utf-8') as f:
            f.write(f"# Top 40 - Semana de {date_str}\n\n")
            f.write("| Rank | Canción | Artista | Álbum |\n")
            f.write("|---|---|---|---|\n")

            for i, (vid, _) in enumerate(top_40, 1):
                track = seen[vid]
                name = track.get('title', 'Desconocido')
                artists = track.get('artists') or []
                artist = artists[0].get('name', 'Desconocido') if artists else 'Desconocido'
                album_data = track.get('album')
                album = album_data.get('name', '-') if isinstance(album_data, dict) else '-'
                f.write(f"| {i} | {name} | {artist} | {album} |\n")

        print(f"📊 Estadísticas guardadas exitosamente en {filename}.")
        return True

    except Exception as e:
        print(f"Error al guardar estadísticas: {e!r}", file=sys.stderr)
        return False


def main():
    open(STATUS_LOG, 'w').close()

    # Si las credenciales expiraron, el script se detiene aquí con instrucciones claras
    yt = get_client()

    config = load_config()
    playlist_id = config['playlist']['id']
    podcasts = config['podcasts']

    print("Playlist ID:", playlist_id)

    episode_ids = []
    for pod in podcasts:
        recent = get_recent_episodes_from_podcast(yt, pod['id'], reverse=pod.get('reverse', False))
        episode_ids.extend(recent)

    if not episode_ids:
        print("⚠️ No se obtuvieron episodios para actualizar la playlist.")
        return

    canciones_necesarias = len(episode_ids) * TRACKS_PER_EPISODE
    mis_canciones = get_favorite_tracks(yt, canciones_necesarias)
    lista_final = build_ruta_diaria(episode_ids, mis_canciones, TRACKS_PER_EPISODE)

    update_playlist(yt, playlist_id, lista_final)
    save_weekly_stats_if_friday(yt)


if __name__ == "__main__":
    main()