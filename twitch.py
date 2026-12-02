import os
import sys
from datetime import datetime, timedelta, timezone

import requests
import yt_dlp

DOSSIER_CLIPS = "clips"


def obtenir_entetes():
    client_id = os.environ.get("TWITCH_CLIENT_ID")
    client_secret = os.environ.get("TWITCH_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise RuntimeError("TWITCH_CLIENT_ID ou TWITCH_CLIENT_SECRET introuvable.")

    reponse = requests.post(
        "https://id.twitch.tv/oauth2/token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "client_credentials",
        },
        timeout=15,
    )
    reponse.raise_for_status()
    token = reponse.json()["access_token"]
    return {"Client-Id": client_id, "Authorization": f"Bearer {token}"}


def trouver_id_streamer(entetes, pseudo):
    reponse = requests.get(
        "https://api.twitch.tv/helix/users",
        headers=entetes,
        params={"login": pseudo},
        timeout=15,
    )
    reponse.raise_for_status()
    donnees = reponse.json()["data"]
    if not donnees:
        raise ValueError(f"Streamer introuvable : {pseudo}")
    return donnees[0]["id"]


def top_clips(pseudo, jours=7, nombre=5):
    entetes = obtenir_entetes()
    streamer_id = trouver_id_streamer(entetes, pseudo)
    debut = datetime.now(timezone.utc) - timedelta(days=jours)

    reponse = requests.get(
        "https://api.twitch.tv/helix/clips",
        headers=entetes,
        params={
            "broadcaster_id": streamer_id,
            "started_at": debut.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "first": nombre,
        },
        timeout=15,
    )
    reponse.raise_for_status()
    return reponse.json()["data"]


def telecharger_clip(clip, dossier=DOSSIER_CLIPS):
    os.makedirs(dossier, exist_ok=True)
    options = {
        "outtmpl": os.path.join(dossier, f"{clip['id']}.%(ext)s"),
        "format": "best[ext=mp4]/best",
        "quiet": True,
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(clip["url"], download=True)
        return ydl.prepare_filename(info)


if __name__ == "__main__":
    pseudo = sys.argv[1] if len(sys.argv) > 1 else input("Pseudo du streamer : ")
    clips = top_clips(pseudo, jours=7, nombre=3)

    for clip in clips:
        print(f"{clip['view_count']} vues | {clip['duration']} s | {clip['title']}")
        chemin = telecharger_clip(clip)
        print(f"  -> telecharge : {chemin}")