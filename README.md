# ⚡ Tapo Tempo (PWA)

Application web progressive (PWA) et moteur d'automatisation autonome pour piloter à distance une prise connectée **TP-Link Tapo** via le Cloud TP-Link selon le calendrier **EDF Tempo** (Bleu, Blanc, Rouge), avec mode **débrayable**, persistance **Supabase** et notifications **ntfy.sh**.

> Architecture inspirée de `cozytouch-pwa` (FastAPI + APScheduler `Europe/Paris` + Render + GitHub).

## 🎯 Fonctionnalités

1. **Pilotage 100 % à distance (aucun PC requis)** :
   * Connexion via l'API Cloud TP-Link (`eu-wap.tplinkcloud.com` / `wap.tplinkcloud.com`).
   * Sélection de votre prise Tapo directement depuis l'interface PWA.
2. **Choix libre par couleur EDF Tempo (cycle 06h00 → 06h00)** :
   * 3 interrupteurs indépendants (**Bleu**, **Blanc**, **Rouge**).
   * Par défaut : **Bleu** et **Blanc** autorisés, **Rouge** bloqué (la prise reste éteinte).
   * Respecte le basculement tarifaire à **06h00** (la nuit qui suit un jour Rouge reste bloquée jusqu'à 06h00 le lendemain).
3. **Plages horaires configurables** :
   * Ex. `22:00 → 06:00` (supporte les plages traversant minuit et l'ajout de plusieurs plages).
4. **Entièrement débrayable** :
   * Bouton **⏸️ Débrayage / ▶️ Réactiver** pour suspendre l'automatisation à tout moment.
   * Boutons de commande manuelle **Allumer / Éteindre / Synchroniser**.

---

## 🛠️ Configuration Supabase (optionnel, 100 % gratuit)

1. Créez un projet sur [supabase.com](https://supabase.com).
2. Ouvrez **SQL Editor > New query**, collez le contenu de `supabase_schema.sql` et cliquez sur **Run**.
3. Récupérez `SUPABASE_URL` et `SUPABASE_KEY` (clé `service_role`).

---

## 🚀 Déploiement sur Render depuis GitHub

1. Poussez ce dossier sur un dépôt GitHub (ex. `tapo-tempo-pwa`).
2. Sur [render.com](https://render.com), créez un **Web Service** connecté à votre dépôt GitHub (Render détecte automatiquement `render.yaml`).
3. Dans **Environment**, ajoutez vos variables :
   * `TAPO_EMAIL` : Email de votre compte Tapo
   * `TAPO_PASSWORD` : Mot de passe de votre compte Tapo *(désactivez la 2FA si elle bloque la connexion API)*
   * *(Optionnel)* `SUPABASE_URL` et `SUPABASE_KEY`
   * *(Optionnel)* `NTFY_TOPIC` et `PWA_URL`
4. Créez un moniteur gratuit toutes les 10 min sur `https://votre-app.onrender.com/health` via **UptimeRobot** ou **cron-job.org** pour éviter que l'instance gratuite Render ne s'endorme.
