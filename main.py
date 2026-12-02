# -*- coding: utf-8 -*-
import json
import os
import re
import shutil
import subprocess
import textwrap
import threading
import time

import customtkinter as ctk
import requests
from google import genai
from google.genai import errors, types

from twitch import obtenir_entetes, telecharger_clip, top_clips

MODELES = ["gemini-3.8-flash", "gemini-3.6-flash","gemini-3.5-flash-lite","gemini-3.1-flash-lite","gemini-3-flash","gemini-2.5-flash","gemini-2.5-flash-lite"]
MAX_ESSAIS_PAR_MODELE = 4
MARGE = 1.0
DOSSIER_SORTIE = "sorties"
FICHIER_FACECAMS = "facecams.json"
DUREE_HOOK = 5

PROMPT = """
Tu es un monteur video expert pour TikTok, Reels et Shorts.
Cette video est un clip Twitch de DUREE_CLIP secondes.
Choisis le segment a garder : retire les secondes mortes au debut et a la fin,
mais garde toute la punchline ou la reaction.

Reponds uniquement avec un objet JSON ayant exactement ces cles :
{
  "debut": nombre de secondes ou commence le segment,
  "fin": nombre de secondes ou finit le segment,
  "hook": "bandeau accrocheur de 6 mots maximum avec un emoji",
  "description": "legende TikTok avec hashtags populaires"
}
"""

PROMPT_FACECAM = """
Cette image est extraite d'un clip Twitch.
Y a-t-il une facecam, c'est-a-dire une petite fenetre incrustee montrant le visage reel
du streamer filme par une webcam (pas un personnage de jeu, pas le gameplay) ?

Si oui, donne la boite la plus SERREE possible autour de cette fenetre uniquement :
les bords de la boite doivent coller aux bords de la fenetre webcam, sans inclure
de gameplay autour. Une facecam occupe en general moins de 30% de la largeur de l'image.

Reponds uniquement avec un objet JSON :
{
  "facecam": true ou false,
  "box_2d": [ymin, xmin, ymax, xmax]
}
Les coordonnees sont normalisees de 0 a 1000. Si facecam vaut false, mets box_2d a [0, 0, 0, 0].
"""

# ---------- Gemini ----------

def erreur_temporaire(erreur):
    if isinstance(erreur, errors.ServerError):
        return True
    return isinstance(erreur, errors.ClientError) and erreur.code == 429


def appeler_gemini(client, contenu, log):
    derniere_erreur = None
    for modele in MODELES:
        for essai in range(1, MAX_ESSAIS_PAR_MODELE + 1):
            try:
                log(f"  Analyse avec {modele} (essai {essai}/{MAX_ESSAIS_PAR_MODELE})...")
                reponse = client.models.generate_content(
                    model=modele,
                    contents=contenu,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json"
                    ),
                )
                return reponse.text
            except (errors.ServerError, errors.ClientError) as erreur:
                if isinstance(erreur, errors.ClientError) and erreur.code == 404:
                    log(f"  Modele {modele} introuvable, on passe au suivant.")
                    derniere_erreur = erreur
                    break
                if not erreur_temporaire(erreur):
                    raise
                derniere_erreur = erreur
                if essai < MAX_ESSAIS_PAR_MODELE:
                    attente = 2 ** essai
                    log(f"  Erreur {erreur.code}. Nouvelle tentative dans {attente} s...")
                    time.sleep(attente)
        log(f"  {modele} est indisponible, passage au modele suivant.")
    raise RuntimeError("Tous les modeles sont surcharges.") from derniere_erreur


def analyser_clip(client, chemin, duree, log):
    log("  Envoi du clip a Gemini...")
    fichier = client.files.upload(file=chemin)
    while fichier.state.name == "PROCESSING":
        time.sleep(2)
        fichier = client.files.get(name=fichier.name)
    if fichier.state.name != "ACTIVE":
        raise RuntimeError("Gemini n'a pas reussi a traiter la video.")

    prompt = PROMPT.replace("DUREE_CLIP", str(duree))
    try:
        texte = appeler_gemini(client, [fichier, prompt], log)
    finally:
        try:
            client.files.delete(name=fichier.name)
        except Exception:
            pass

    donnees = json.loads(texte)
    if isinstance(donnees, list):
        donnees = donnees[0]
    debut = max(0.0, float(donnees["debut"]) - MARGE)
    fin = min(float(duree), float(donnees["fin"]) + MARGE)
    if fin <= debut:
        raise ValueError(f"Horodatages incoherents : debut={debut}, fin={fin}")
    return debut, fin, donnees.get("hook", ""), donnees.get("description", "")


# ---------- Facecam ----------

def charger_facecams():
    if os.path.exists(FICHIER_FACECAMS):
        with open(FICHIER_FACECAMS, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def sauver_facecams(donnees):
    with open(FICHIER_FACECAMS, "w", encoding="utf-8") as f:
        json.dump(donnees, f)


def dimensions_video(chemin):
    sortie = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", chemin,
        ],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    largeur, hauteur = sortie.split("x")
    return int(largeur), int(hauteur)


def detecter_facecam(client, chemin, log):
    image = "frame_temp.jpg"
    subprocess.run(
        ["ffmpeg", "-y", "-ss", "1", "-i", chemin, "-frames:v", "1", image],
        check=True, capture_output=True,
    )
    with open(image, "rb") as f:
        octets = f.read()
    os.remove(image)

    contenu = [types.Part.from_bytes(data=octets, mime_type="image/jpeg"), PROMPT_FACECAM]
    texte = appeler_gemini(client, contenu, log)
    donnees = json.loads(texte)
    if isinstance(donnees, list):
        donnees = donnees[0]

    box = donnees.get("box_2d") or [0, 0, 0, 0]
    if not donnees.get("facecam") or box[2] - box[0] < 30 or box[3] - box[1] < 30:
        return {"present": False}
    return {"present": True, "box": box}


def facecam_du_streamer(client, pseudo, chemin, log):
    cache = charger_facecams()
    cle = pseudo.lower()
    if cle not in cache:
        log("  Detection de la facecam (une seule fois par streamer)...")
        cache[cle] = detecter_facecam(client, chemin, log)
        sauver_facecams(cache)
    return cache[cle]


# ---------- Hook incruste ----------

def nettoyer_hook(hook):
    # drawtext n'affiche pas les emojis : on les retire
    # \u2019 = apostrophe typographique (ecrite en code pour eviter les soucis d'encodage)
    texte = re.sub(r"[^\w\s!?.,:'\u2019\-]", "", hook)
    texte = re.sub(r"\s+", " ", texte).strip()
    return texte.upper()


def chemin_police():
    chemin = "C:/Windows/Fonts/arialbd.ttf"
    if os.name == "nt" and os.path.exists(chemin):
        return "C\\:/Windows/Fonts/arialbd.ttf"
    return None


def filtre_hook(hook, y_depart):
    texte = nettoyer_hook(hook)
    if not texte:
        return "", []

    police = chemin_police()
    lignes = textwrap.wrap(texte, width=18)[:3]
    filtres = []
    fichiers = []
    for i, ligne in enumerate(lignes):
        nom = f"hook_temp_{i}.txt"
        with open(nom, "w", encoding="utf-8") as f:
            f.write(ligne)
        fichiers.append(nom)

        parametres = []
        if police:
            parametres.append(f"fontfile='{police}'")
        parametres += [
            f"textfile={nom}",
            "fontsize=70",
            "fontcolor=white",
            "borderw=5",
            "bordercolor=black",
            "x=(w-text_w)/2",
            f"y={y_depart + i * 90}",
            f"enable='between(t,0,{DUREE_HOOK})'",
        ]
        filtres.append("drawtext=" + ":".join(parametres))
    return ",".join(filtres), fichiers


# ---------- Montage ----------

def monter_clip(chemin, debut, fin, sortie, facecam=None, hook=""):
    commande = [
        "ffmpeg", "-y",
        "-ss", str(debut),
        "-i", chemin,
        "-t", str(fin - debut),
    ]

    if facecam and facecam.get("present"):
        largeur, hauteur = dimensions_video(chemin)
        ymin, xmin, ymax, xmax = facecam["box"]
        marge_x = (xmax - xmin) * 0.1
        marge_y = (ymax - ymin) * 0.1
        x1 = max(0, int((xmin - marge_x) / 1000 * largeur))
        x2 = min(largeur, int((xmax + marge_x) / 1000 * largeur))
        y1 = max(0, int((ymin - marge_y) / 1000 * hauteur))
        y2 = min(hauteur, int((ymax + marge_y) / 1000 * hauteur))
        w = (x2 - x1) // 2 * 2
        h = (y2 - y1) // 2 * 2

        filtre = (
            "[0:v]split=2[a][b];"
            f"[a]crop={w}:{h}:{x1}:{y1},"
            "scale=1080:640:force_original_aspect_ratio=increase,crop=1080:640[haut];"
            "[b]crop=ih*27/32:ih,scale=1080:1280[bas];"
            "[haut][bas]vstack=inputs=2[v]"
        )
        y_hook = 680  # juste sous la facecam
    else:
        filtre = "[0:v]crop=ih*9/16:ih,scale=1080:1920[v]"
        y_hook = 220

    dessin, fichiers = filtre_hook(hook, y_hook)
    etiquette = "[v]"
    if dessin:
        filtre += f";[v]{dessin}[vout]"
        etiquette = "[vout]"

    commande += ["-filter_complex", filtre, "-map", etiquette, "-map", "0:a?"]
    commande += [
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-c:a", "aac",
        sortie,
    ]

    try:
        subprocess.run(
            commande, check=True, capture_output=True,
            text=True, encoding="utf-8", errors="replace",
        )
    except subprocess.CalledProcessError as erreur:
        details = (erreur.stderr or "")[-400:]
        raise RuntimeError(f"FFmpeg a echoue : {details}") from erreur
    finally:
        for nom in fichiers:
            if os.path.exists(nom):
                os.remove(nom)


# ---------- Clip depuis un lien ----------

def clip_depuis_url(url):
    resultat = re.search(r"(?:clips\.twitch\.tv/|/clip/)([A-Za-z0-9_-]+)", url)
    if not resultat:
        raise ValueError("lien de clip non reconnu")
    slug = resultat.group(1)

    reponse = requests.get(
        "https://api.twitch.tv/helix/clips",
        headers=obtenir_entetes(),
        params={"id": slug},
        timeout=15,
    )
    reponse.raise_for_status()
    donnees = reponse.json()["data"]
    if not donnees:
        raise ValueError("clip introuvable (supprime ou lien incorrect)")
    return donnees[0]


# ---------- Traitement d'un clip ----------

def traiter_un_clip(client, clip, pseudo, log):
    base = os.path.join(DOSSIER_SORTIE, clip["id"])
    if os.path.exists(base + ".mp4"):
        log("  Deja traite, on passe (supprime le .mp4 de 'sorties' pour le refaire).\n")
        return

    log("  Telechargement...")
    chemin = telecharger_clip(clip)
    debut, fin, hook, description = analyser_clip(client, chemin, clip["duration"], log)
    log(f"  Segment retenu : {debut:.1f}s -> {fin:.1f}s")

    try:
        facecam = facecam_du_streamer(client, pseudo, chemin, log)
    except Exception as erreur:
        log(f"  Detection facecam impossible ({erreur}), montage centre.")
        facecam = {"present": False}

    if facecam.get("present"):
        log("  Montage : facecam en haut, jeu en bas, hook incruste...")
    else:
        log("  Pas de facecam, montage vertical centre, hook incruste...")
    monter_clip(chemin, debut, fin, base + ".mp4", facecam, hook)

    with open(base + ".txt", "w", encoding="utf-8") as f:
        f.write(f"TITRE : {clip['title']}\n")
        f.write(f"SOURCE : {clip['url']}\n\n")
        f.write(f"HOOK : {hook}\n\n")
        f.write(f"DESCRIPTION : {description}\n")
    log(f"  OK : {base}.mp4\n")


# ---------- Interface ----------

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Robot de clipping Twitch")
        self.geometry("720x820")
        ctk.set_appearance_mode("dark")

        ctk.CTkLabel(self, text="Cle API Gemini").pack(anchor="w", padx=20, pady=(15, 0))
        self.champ_cle = ctk.CTkEntry(self, show="*")
        self.champ_cle.pack(fill="x", padx=20, pady=5)
        cle_env = os.environ.get("GEMINI_API_KEY")
        if cle_env:
            self.champ_cle.insert(0, cle_env)

        self.onglets = ctk.CTkTabview(self, height=230)
        self.onglets.pack(fill="x", padx=20, pady=10)
        onglet_streamer = self.onglets.add("Par streamer")
        onglet_lien = self.onglets.add("Par lien de clip")

        # Onglet 1 : streamer
        ctk.CTkLabel(onglet_streamer, text="Streamer (pseudo Twitch)").pack(anchor="w")
        self.champ_streamer = ctk.CTkEntry(onglet_streamer, placeholder_text="ex : IShowSpeed")
        self.champ_streamer.pack(fill="x", pady=5)

        ligne = ctk.CTkFrame(onglet_streamer, fg_color="transparent")
        ligne.pack(fill="x", pady=5)
        ctk.CTkLabel(ligne, text="Periode (jours)").pack(side="left")
        self.menu_jours = ctk.CTkOptionMenu(ligne, values=["1", "7", "30"], width=80)
        self.menu_jours.set("7")
        self.menu_jours.pack(side="left", padx=10)
        ctk.CTkLabel(ligne, text="Nombre de clips").pack(side="left", padx=(20, 0))
        self.champ_nombre = ctk.CTkEntry(ligne, width=60)
        self.champ_nombre.insert(0, "3")
        self.champ_nombre.pack(side="left", padx=10)

        self.bouton_streamer = ctk.CTkButton(
            onglet_streamer, text="Lancer (clips les plus vus)", command=self.lancer_streamer
        )
        self.bouton_streamer.pack(fill="x", pady=10)

        # Onglet 2 : liens
        ctk.CTkLabel(onglet_lien, text="Lien(s) de clip Twitch (un par ligne)").pack(anchor="w")
        self.champ_liens = ctk.CTkTextbox(onglet_lien, height=80)
        self.champ_liens.pack(fill="x", pady=5)

        self.bouton_lien = ctk.CTkButton(
            onglet_lien, text="Traiter ce(s) clip(s)", command=self.lancer_liens
        )
        self.bouton_lien.pack(fill="x", pady=10)

        self.barre = ctk.CTkProgressBar(self)
        self.barre.set(0)
        self.barre.pack(fill="x", padx=20, pady=5)

        ctk.CTkLabel(self, text="Journal").pack(anchor="w", padx=20, pady=(10, 0))
        self.journal = ctk.CTkTextbox(self, height=350)
        self.journal.pack(fill="both", expand=True, padx=20, pady=(5, 20))

    # --- utilitaires interface ---

    def log(self, message):
        self.after(0, self._ecrire, message)

    def _ecrire(self, message):
        self.journal.insert("end", message + "\n")
        self.journal.see("end")

    def progression(self, valeur):
        self.after(0, self.barre.set, valeur)

    def bloquer_boutons(self):
        self.bouton_streamer.configure(state="disabled")
        self.bouton_lien.configure(state="disabled")
        self.barre.set(0)

    def activer_boutons(self):
        self.bouton_streamer.configure(state="normal")
        self.bouton_lien.configure(state="normal")

    def verifier_prerequis(self):
        cle = self.champ_cle.get().strip()
        if not cle:
            self.log("Saisis ta cle API Gemini.")
            return None
        if shutil.which("ffmpeg") is None:
            self.log("FFmpeg n'est pas installe ou n'est pas dans le PATH.")
            return None
        return cle

    # --- lancement ---

    def lancer_streamer(self):
        cle = self.verifier_prerequis()
        if not cle:
            return
        pseudo = self.champ_streamer.get().strip()
        if not pseudo:
            self.log("Saisis un pseudo de streamer.")
            return
        try:
            nombre = int(self.champ_nombre.get())
        except ValueError:
            self.log("Le nombre de clips doit etre un entier.")
            return

        jours = int(self.menu_jours.get())
        self.bloquer_boutons()
        threading.Thread(
            target=self.traiter_streamer, args=(pseudo, jours, nombre, cle), daemon=True
        ).start()

    def lancer_liens(self):
        cle = self.verifier_prerequis()
        if not cle:
            return
        liens = [l.strip() for l in self.champ_liens.get("1.0", "end").splitlines() if l.strip()]
        if not liens:
            self.log("Colle au moins un lien de clip Twitch.")
            return

        self.bloquer_boutons()
        threading.Thread(
            target=self.traiter_liens, args=(liens, cle), daemon=True
        ).start()

    # --- traitements (threads) ---

    def traiter_streamer(self, pseudo, jours, nombre, cle):
        try:
            client = genai.Client(api_key=cle)
            os.makedirs(DOSSIER_SORTIE, exist_ok=True)

            self.log(f"Recherche des clips de {pseudo} ({jours} jours)...")
            clips = top_clips(pseudo, jours=jours, nombre=nombre)
            if not clips:
                self.log("Aucun clip trouve sur cette periode.")
                return
            self.log(f"{len(clips)} clip(s) trouve(s).\n")
            self.boucle(client, [(clip, pseudo) for clip in clips])
        except Exception as erreur:
            self.log(f"Erreur : {erreur}")
        finally:
            self.after(0, self.activer_boutons)

    def traiter_liens(self, liens, cle):
        try:
            client = genai.Client(api_key=cle)
            os.makedirs(DOSSIER_SORTIE, exist_ok=True)

            elements = []
            for lien in liens:
                try:
                    clip = clip_depuis_url(lien)
                    elements.append((clip, clip["broadcaster_name"]))
                except Exception as erreur:
                    self.log(f"Lien ignore ({lien}) : {erreur}")

            if not elements:
                self.log("Aucun clip valide.")
                return
            self.log(f"{len(elements)} clip(s) a traiter.\n")
            self.boucle(client, elements)
        except Exception as erreur:
            self.log(f"Erreur : {erreur}")
        finally:
            self.after(0, self.activer_boutons)

    def boucle(self, client, elements):
        total = len(elements)
        for i, (clip, pseudo) in enumerate(elements, start=1):
            self.log(f"[{i}/{total}] {clip['title']} ({clip['view_count']} vues)")
            try:
                traiter_un_clip(client, clip, pseudo, self.log)
            except Exception as erreur:
                self.log(f"  Erreur sur ce clip : {erreur}\n")
            self.progression(i / total)
        self.log(f"Termine. Resultats dans le dossier '{DOSSIER_SORTIE}'.")


if __name__ == "__main__":
    App().mainloop()