# Twitch to TikTok AI Clipper

Application desktop en Python permettant d'automatiser la création de vidéos verticales (TikTok, Reels, YouTube Shorts) à partir de clips Twitch, propulsée par l'API **Google Gemini** et **FFmpeg**.

## Aperçu
<img width="1362" height="767" alt="Capture d&#39;écran 2026-12-02 171046" src="https://github.com/user-attachments/assets/0956172a-dfc2-44f8-8c11-a5f91304ea66" />

## Exemple de rendu

https://github.com/user-attachments/assets/a71e55fc-84f8-49aa-9c9c-8d9a61a9ff0d

## Fonctionnalités

* **Récupération automatisée (API Twitch Helix + yt-dlp) :** Extraction des clips les plus vus d'un streamer sur une période donnée (1, 7 ou 30 jours) ou traitement direct via une liste d'URLs.
* **Analyse multimodale par IA (Gemini) :**
  * Identification automatique des temps forts (suppression des temps morts en début et fin de clip).
  * Génération d'un *hook* (accroche) et d'une description optimisée avec hashtags.
  * Détection spatiale (`box_2d`) de la webcam du streamer avec mise en cache locale par créateur (`facecams.json`) pour éviter les appels API redondants.
* **Montage vidéo automatisé (FFmpeg) :**
  * Recadrage dynamique au format vertical **9:16 (1080×1920)**.
  * Superposition (`vstack`) de la facecam en haut (1080×640) et du gameplay en bas (1080×1280) si une webcam est détectée.
  * Incrustation typographique du *hook* durant les 5 premières secondes.
* **Interface graphique (CustomTkinter) :** Exécution asynchrone (multithreading) avec barre de progression et journal d'événements en temps réel.

## Prérequis

* **Python 3.10+**
* **FFmpeg** et **FFprobe** installés et ajoutés au `PATH` système.
* Une clé API **Google Gemini** (Google AI Studio).
* Des identifiants développeur **Twitch** (`Client ID` et `Client Secret`).

## Installation

1. Cloner le dépôt :
   ```bash
   git clone [https://github.com/Mathis-T53/twitch-to-tiktok.git](https://github.com/Mathis-T53/twitch-to-tiktok.git)
   cd twitch-to-tiktok
