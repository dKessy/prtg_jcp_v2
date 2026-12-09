# Moniteur PRTG JCP — v2

Tableau de bord des capteurs PRTG de JCP : chaque capteur devient un module 3D qui tourne autour du titre
(lancer à la souris, fiche détaillée avec les canaux, recherche, filtres par groupe et par état, vue grille, épinglés).

En bas de la page, la section **Trafic réseau (IPFIX)** reprend le capteur IPFIX de PRTG :
jauges de débit par canal, graphique empilé (10 heures / 2 jours / 30 jours), une fenêtre par classement
(adresses IP les plus actives, connexions les plus utilisées, protocoles les plus utilisés) et le tableau des canaux.

- `backup/` — backend Python (FastAPI) : interroge l'API PRTG avec le token et renvoie les capteurs listés dans `sensors.json`
- `site-prtg/` — site React + Vite

## Lancer

Backend (créer `backup/.env` à partir de `backup/.env.example`, avec `PRTG_URL`, `PRTG_TOKEN` et `IPFIX_SENSOR_ID`) :

```bash
cd backup
pip install -r requirements.txt
uvicorn main:app --port 8000
```

Site :

```bash
cd site-prtg
npm install
npm run dev
```

Puis ouvrir http://localhost:5173 — ou http://localhost:5173/?demo pour voir le rendu avec des valeurs fictives, sans PRTG.

## Capteur IPFIX

- `IPFIX_SENSOR_ID` : ID du capteur (visible dans l'URL `sensor.htm?id=...`), 18676 par défaut.
- `IPFIX_TOPNUMBER` : classement à lire, `live` = celui en cours.
- Endpoint : `GET /api/prtg/ipfix?range=10h|2j|30j`. Si une partie échoue (historique, classement…), le reste s'affiche quand même.
- Les classements sont lus via `table.xml?content=topdata`. Pour voir les colonnes exactes renvoyées par votre PRTG :
  http://localhost:8000/api/prtg/ipfix/raw/1 (puis 2 et 3).

## Sécurité HTTPS (optionnel)

Par défaut, le certificat de PRTG n'est pas vérifié (certificat auto-signé). Pour le vérifier, ajoutez dans `backup/.env` :
`PRTG_VERIFY=C:\chemin\vers\prtg.pem` (certificat exporté depuis PRTG), ou `PRTG_VERIFY=true` si le certificat est public.

## Déployer sur une VM Debian (12 ou 13)

Le site tourne derrière **nginx** : nginx sert les pages compilées et relaie `/api/` vers le backend Python, qui écoute seulement en local (`127.0.0.1:8000`) et tourne en service **systemd** (redémarre seul en cas d'erreur et au démarrage de la VM).

```bash
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/dKessy/prtg_jcp_v2 /opt/prtg-jcp
cd /opt/prtg-jcp && sudo bash deploy/install.sh
```

Puis mettre le token PRTG et redémarrer :

```bash
sudo nano /opt/prtg-jcp/backup/.env
sudo systemctl restart prtg-jcp
```

Le site est alors sur `http://IP-de-la-VM/` (`/?demo` pour la démo).

Options de `install.sh` :

- `SERVER_NAME=moniteur.exemple.local` : nom du site (par défaut, n'importe quelle adresse) ;
- `SITE_USER=admin SITE_PASSWORD='...'` : protège tout le site par un mot de passe.

```bash
sudo SITE_USER=admin SITE_PASSWORD='MotDePasse' bash deploy/install.sh
```

Mettre à jour après un `git push` :

```bash
cd /opt/prtg-jcp && sudo bash deploy/update.sh
```

Commandes utiles :

| But | Commande |
|---|---|
| État du backend | `systemctl status prtg-jcp` |
| Journal du backend | `journalctl -u prtg-jcp -f` |
| Tester l'API | `curl http://127.0.0.1:8000/api/health` |
| Tester nginx | `sudo nginx -t` |

À savoir :

- la VM doit pouvoir joindre le serveur PRTG (`PRTG_URL`) : l'installation le vérifie à la fin ;
- le token ne quitte jamais la VM, mais quiconque ouvre le site voit les données PRTG : le laisser sur le réseau interne, ou activer le mot de passe ;
- `backup/.env` n'est lisible que par le service (`chmod 600`) ;
- `sensors.json` est relu en direct par le backend ; relancer `update.sh` pour que les cartes vides du site le reprennent aussi ;
- pour HTTPS, voir la fin de `deploy/nginx-prtg-jcp.conf` (certbot ou certificat interne).
