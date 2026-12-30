# garmin-mcp

Ton serveur MCP local pour lire Garmin Connect depuis Claude, en direct et en lecture seule.

```
Claude Desktop ──stdio──> garmin-mcp (ton Mac) ──https──> API personnelle Garmin
```

Claude Desktop démarre et arrête le serveur lui-même. Il n'ouvre aucun port et n'écrit rien chez Garmin.

## Installer (macOS)

1. **Placer le dossier** directement dans ton dossier personnel : `~/garmin-mcp`.
   macOS restreint l'accès des applications à Documents, Bureau et Téléchargements : évite-les.

2. **Installer [uv](https://docs.astral.sh/uv/)**, qui gère Python et les dépendances :

   ```bash
   brew install uv
   ```

3. **Installer le serveur**, avec les versions exactes de `uv.lock` :

   ```bash
   cd ~/garmin-mcp
   uv sync --frozen --no-dev
   ```

4. **Créer ta clé** sur <https://connect.garmin.com/app/settings/personalApiToken> (1 an maximum, affichée une seule fois), puis l'enregistrer :

   ```bash
   .venv/bin/garmin-mcp setup
   ```

   La clé est testée, puis écrite dans `~/.config/garmin/connect-personal-api-key`, lisible par toi seul.

5. **Vérifier chaque type de donnée :**

   ```bash
   .venv/bin/garmin-mcp check
   ```

   Cette sortie ne contient aucune valeur personnelle : tu peux la coller à Claude si une ligne dit `ÉCHEC` ou `vide`.

6. **Brancher Claude Desktop :**

   ```bash
   .venv/bin/garmin-mcp config
   ```

   Dans Claude Desktop : Settings → Developer → Edit Config. Ajoute le bloc affiché. Si le fichier a déjà des clés, garde-les. Si `mcpServers` existe déjà, ajoute seulement `garmin` dedans.

7. **Quitter Claude Desktop avec Cmd + Q**, relancer, puis demander : « Liste mes 5 dernières activités Garmin. »

Si tu déplaces le dossier, refais les étapes 3 et 6 : la configuration contient un chemin absolu.

## Les outils

| Outil | Donnée |
|---|---|
| `list_activities` | Activités : allure, FC, zones, charge, VO2 max de la séance |
| `get_activity` | Détail d'une activité |
| `training_volume` | Volume par semaine ou par mois, jusqu'à 4 ans par appel |
| `get_sleep` | Sommeil : durée, phases, score, coucher et réveil |
| `get_hrv` | VFC nocturne, plage équilibrée, statut |
| `get_body_battery` | Charge, décharge, plus haut, plus bas |
| `get_daily_summary` | FC de repos, stress, Body Battery, pas |
| `get_vo2max` | VO2 max quotidienne |
| `get_weight` | Poids et composition |
| `get_heart_rate_zones` | Zones de FC |
| `garmin_get` | Tout autre endpoint de l'API personnelle, en lecture |

Les outils de santé acceptent `group` = `day`, `week` ou `month`, et 400 jours par appel.

Pas de prédictions de course ni de records : je n'en ai pas trouvé dans l'API personnelle. Pas de laps : prévus en v2, depuis les fichiers FIT.

## Confidentialité

- La clé ne part que vers Garmin, en HTTPS.
- Ton nom, tes identifiants d'appareil et tes coordonnées GPS sont retirés des réponses. Les noms d'activités restent, et peuvent contenir une ville.
- Le reste est lu par Claude, donc transmis à Anthropic comme le contenu d'un chat.
- Aucune donnée d'entraînement n'est stockée sur le disque. Seuls la clé et un jeton de 24 h le sont, dans `~/.config/garmin`.

## Entretenir

| Situation | Action |
|---|---|
| Clé expirée | Nouvelle clé, puis `.venv/bin/garmin-mcp setup`. Pas besoin de redémarrer Claude |
| Une donnée ne sort plus | `.venv/bin/garmin-mcp check`, puis montre la sortie à Claude |
| Mettre à jour les dépendances | `uv lock --upgrade && uv sync && uv run pytest` |
| Mettre à jour le client Garmin | Changer sa version dans `pyproject.toml`, puis la ligne du dessus |
| Désinstaller | Retirer `garmin` de la configuration, supprimer la clé chez Garmin, puis `~/garmin-mcp` et `~/.config/garmin` |

Journal de Claude Desktop : `~/Library/Logs/Claude/mcp-server-garmin.log`.

## Le code

- `garmin_data.py` : appels à Garmin, limite de débit, découpage des périodes, mise en tableau.
- `garmin_mcp.py` : les outils MCP et les commandes.
- `tests/` : le vrai serveur, lancé comme par Claude, face à un faux Garmin.

L'authentification et les URL viennent du [client officiel de Garmin](https://github.com/garmin/connect-personal-api-python) (Apache 2.0).

Garmin ne documente pas publiquement la forme de toutes ses réponses. Quand une réponse n'est pas reconnue, l'outil le dit et montre sa structure au lieu de renvoyer un tableau vide sans explication.
