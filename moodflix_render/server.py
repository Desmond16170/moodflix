import os
import math
import requests
from flask import Flask, request, jsonify, send_from_directory
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__, static_folder="public")

TMDB_KEY = os.getenv("TMDB_API_KEY")
TMDB_BASE = "https://api.themoviedb.org/3"

# ──────────────────────────────────────────────
# MAPEOS
# ──────────────────────────────────────────────

MOOD_GENRES = {
    "happy":          {"boost": [35, 12, 16],       "avoid": [27, 18]},
    "sad":            {"boost": [18, 10749, 10402],  "avoid": [28, 35]},
    "stressed":       {"boost": [35, 16, 10751],     "avoid": [53, 27, 9648]},
    "bored":          {"boost": [28, 12, 878, 53],   "avoid": [99]},
    "anxious":        {"boost": [35, 16, 10751],     "avoid": [27, 53, 9648, 28]},
    "overstimulated": {"boost": [99, 16, 10751],     "avoid": [28, 53, 27, 878]},
    "relaxed":        {"boost": [99, 10749, 18],     "avoid": [28, 53]},
    "nostalgic":      {"boost": [18, 10749, 10402],  "avoid": [878]},
    "adventurous":    {"boost": [12, 28, 878, 14],   "avoid": [99]},
}

ACTIVITY_GENRES = {
    "eating":      [18, 10749, 9648, 35],
    "breakfast":   [35, 16, 99, 10749],
    "lazy":        [35, 16, 10751, 18],
    "drawing":     [99, 10402, 18],
    "knitting":    [18, 10749, 10402, 99],
    "study":       [99, 10402],
    "painting":    [99, 18, 10402],
    "overwhelmed": [35, 16, 10751],
}

ENERGY_PARAMS = {
    "zero":   {"sort": "vote_average.desc", "vote_min": 7.5},
    "low":    {"sort": "vote_average.desc", "vote_min": 7.0},
    "medium": {"sort": "popularity.desc",   "vote_min": 6.5},
    "high":   {"sort": "popularity.desc",   "vote_min": 6.0},
}

# avoid ahora es una lista de ids
AVOID_GENRE_MAP = {
    "no_horror":   [27],
    "no_drama":    [18],
    "no_action":   [28, 12],
    "no_comedy":   [35],
    "no_romance":  [10749],
    "no_scifi":    [878],
    "no_violence": [27, 53],
}

# ──────────────────────────────────────────────
# HELPERS
# ──────────────────────────────────────────────

def build_genre_list(activity, mood):
    act_genres   = ACTIVITY_GENRES.get(activity, [])
    mood_boost   = MOOD_GENRES.get(mood, {}).get("boost", [])
    intersection = [g for g in act_genres if g in mood_boost]
    union = list(dict.fromkeys(intersection + mood_boost + act_genres))
    return union[:3]

def score_movie(movie, activity, mood, energy):
    score = 0
    genres = movie.get("genre_ids", [])
    for g in ACTIVITY_GENRES.get(activity, []):
        if g in genres: score += 3
    for g in MOOD_GENRES.get(mood, {}).get("boost", []):
        if g in genres: score += 4
    for g in MOOD_GENRES.get(mood, {}).get("avoid", []):
        if g in genres: score -= 5
    score += (movie.get("vote_average") or 0) * 0.5
    score += math.log10((movie.get("popularity") or 1) + 1)
    runtime = movie.get("runtime") or 120
    if energy == "zero" and runtime > 100: score -= 3
    if energy == "low"  and runtime > 130: score -= 2
    return score

def fetch_pages(endpoint, params, pages=[1, 2]):
    movies, seen = [], set()
    for page in pages:
        r = requests.get(endpoint, params={**params, "page": page}, timeout=10)
        for m in r.json().get("results", []):
            if m["id"] not in seen:
                seen.add(m["id"])
                movies.append(m)
    return movies

def enrich(m):
    media = m.get("_media_type", "movie")
    base  = f"{TMDB_BASE}/{media}/{m['id']}"
    detail = requests.get(base, params={"api_key": TMDB_KEY, "language": "es-MX"}, timeout=10).json()
    videos = requests.get(f"{base}/videos", params={"api_key": TMDB_KEY, "language": "es-MX"}, timeout=10).json()

    trailer = next(
        (v for v in videos.get("results", []) if v.get("type") == "Trailer" and v.get("site") == "YouTube"),
        None
    )
    title    = detail.get("title") or detail.get("name") or "—"
    orig     = detail.get("original_title") or detail.get("original_name") or title
    runtime  = detail.get("runtime") or 0
    seasons  = detail.get("number_of_seasons")
    ep_rt    = detail.get("episode_run_time") or []
    if seasons:
        dur = f"{seasons} temporada{'s' if seasons > 1 else ''}"
    elif runtime:
        dur = f"{runtime // 60}h {runtime % 60}min"
    elif ep_rt:
        dur = f"~{ep_rt[0]} min/ep"
    else:
        dur = "—"

    release = detail.get("release_date") or detail.get("first_air_date") or ""
    return {
        "id":             m["id"],
        "title":          title,
        "title_original": orig,
        "year":           release[:4] or "—",
        "overview":       detail.get("overview") or m.get("overview", ""),
        "poster":         f"https://image.tmdb.org/t/p/w500{m['poster_path']}" if m.get("poster_path") else None,
        "genres":         [g["name"] for g in detail.get("genres", [])[:3]],
        "runtime":        dur,
        "rating":         f"{detail.get('vote_average', 0):.1f}",
        "trailer_key":    trailer["key"] if trailer else None,
        "netflix_search": requests.utils.quote(orig),
    }

# ──────────────────────────────────────────────
# ENDPOINTS
# ──────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory("public", "index.html")

@app.route("/api/health")
def health():
    return jsonify({"ok": True, "tmdb": bool(TMDB_KEY)})

@app.route("/api/recommend", methods=["POST"])
def recommend():
    if not TMDB_KEY:
        return jsonify({"error": "Falta TMDB_API_KEY en el archivo .env"}), 500

    body         = request.get_json()
    content_type = body.get("content_type", "any")
    activity     = body.get("activity")
    mood         = body.get("mood")
    energy       = body.get("energy")
    avoid_list   = body.get("avoid", [])   # ahora es una lista de strings

    if not all([activity, mood, energy]):
        return jsonify({"error": "Faltan filtros"}), 400

    try:
        energy_params  = ENERGY_PARAMS.get(energy, ENERGY_PARAMS["medium"])
        genre_list     = build_genre_list(activity, mood)

        # Construir lista de géneros a excluir desde múltiples avoid
        exclude_set = set(MOOD_GENRES.get(mood, {}).get("avoid", []))
        for av in avoid_list:
            exclude_set.update(AVOID_GENRE_MAP.get(av, []))
        exclude_genres = list(exclude_set)

        base_params = {
            "api_key":          TMDB_KEY,
            "language":         "es-MX",
            "sort_by":          energy_params["sort"],
            "vote_average.gte": energy_params["vote_min"],
            "vote_count.gte":   300,
            "with_genres":      "|".join(map(str, genre_list)),
            "without_genres":   ",".join(map(str, exclude_genres)),
        }

        movies = []

        if content_type == "anime":
            anime_params = {
                "api_key":               TMDB_KEY,
                "language":              "es-MX",
                "sort_by":               energy_params["sort"],
                "vote_average.gte":      energy_params["vote_min"],
                "vote_count.gte":        100,
                "with_genres":           "16",
                "with_original_language":"ja",
                "without_genres":        ",".join(map(str, exclude_genres)),
            }
            raw = fetch_pages(f"{TMDB_BASE}/discover/tv", anime_params)
            for m in raw: m["_media_type"] = "tv"
            movies = raw

        elif content_type == "series":
            raw = fetch_pages(f"{TMDB_BASE}/discover/tv", base_params)
            for m in raw: m["_media_type"] = "tv"
            movies = raw

        elif content_type == "movie":
            raw = fetch_pages(f"{TMDB_BASE}/discover/movie", base_params)
            for m in raw: m["_media_type"] = "movie"
            movies = raw

        else:
            r_mov = fetch_pages(f"{TMDB_BASE}/discover/movie", base_params)
            for m in r_mov: m["_media_type"] = "movie"
            r_tv  = fetch_pages(f"{TMDB_BASE}/discover/tv", base_params)
            for m in r_tv:  m["_media_type"] = "tv"
            movies = r_mov + r_tv

        movies.sort(key=lambda m: score_movie(m, activity, mood, energy), reverse=True)
        top3    = movies[:3]
        results = [enrich(m) for m in top3]

        return jsonify({"results": [r for r in results if r]})

    except Exception as e:
        print(f"Error: {e}")
        return jsonify({"error": f"Error: {str(e)}"}), 500

# ──────────────────────────────────────────────

if __name__ == "__main__":
    port = int(os.getenv("PORT", 3000))
    if not TMDB_KEY:
        print("\n⚠️  TMDB_API_KEY no configurada.")
    print(f"\n🎬 MoodFlix corriendo en http://localhost:{port}\n")
    app.run(port=port, debug=False)
