# dbt-mcp

Serveur **Model Context Protocol (MCP)** pour automatiser un workflow de développement dbt sur un dépôt Git externe. Il expose neuf outils via **FastMCP / Streamable HTTP**, et délègue la compilation au **MCP officiel dbt Labs**, lancé comme processus séparé.

Ce projet reprend l'approche du [Dataform MCP de Julien](https://github.com/julien-ducastel-viseo/dataform-mcp/blob/main/README.md) : l'agent orchestre les appels, tandis que le serveur exécute les opérations sur les workspaces. Le code applicatif est regroupé dans `server.py`.

> **État au 30 décembre 2026 :** les neuf outils sont découverts via HTTP dans Docker. Les opérations de création, lecture, écriture, compilation, commit, push et suppression ont été testées localement sur des scénarios distincts. Le déploiement Cloud Run et le workflow complet multi-requêtes sur Cloud Run ne sont **pas encore validés**.

## 1. Architecture

- **Google ADK (à intégrer ultérieurement)** : lit les tickets Jira, décide des modifications et orchestre les outils.
- **dbt-mcp (`server.py`)** : crée un clone Git temporaire par exécution, lit/écrit les modèles, contrôle les branches, committe, pousse et supprime les clones.
- **MCP officiel dbt Labs 2.10.4** : fournit l'outil `compile`, appelé en sous-processus via le protocole MCP `stdio`.
- **dbt Core 1.12.8 + dbt-bigquery 1.12.5** : exécutent les commandes dbt sur le projet cloné.
- **GitHub** : héberge le dépôt dbt source et les branches de livraison.
- **BigQuery** : backend du projet dbt, configuré par `profiles.yml` et des identifiants Google Cloud autorisés.

Les deux serveurs MCP utilisent **deux environnements Python distincts**, car les versions installées de FastMCP et du MCP officiel imposent des versions incompatibles du SDK `mcp`.

### Structure du dépôt

```text
dbt-mcp/
├── server.py            # Les 9 outils et le serveur HTTP
├── pyproject.toml       # Dépendances de l'application
├── uv.lock              # Résolution figée des dépendances
├── Dockerfile           # Image Linux avec 2 environnements Python
├── .dockerignore
├── .gitignore
└── README.md
```

Les clones de travail sont créés dans le dossier temporaire du système, sous `dbt-mcp-workspaces/`, et **non** dans le dépôt `dbt-mcp`.

## 2. Outils exposés

| Outil | Paramètres | Fonction |
|---|---|---|
| `create_workspace` | `ticket_id` | Clone le dépôt configuré, crée une branche dédiée et retourne un `workspace_id` unique. |
| `pull_workspace` | `workspace_id` | Récupère la branche de base et tente un fast-forward uniquement si le workspace est propre. |
| `list_dbt_files` | `workspace_id` | Liste les `.sql`, `.yml`, `.yaml` sous `models/`. |
| `get_dbt_file_content` | `workspace_id`, `file_path` | Lit un fichier autorisé sous `models/`. |
| `write_dbt_file_content` | `workspace_id`, `file_path`, `content` | Crée ou modifie un fichier autorisé, avec fins de ligne LF. |
| `compile_workspace` | `workspace_id`, `node_selection` (optionnel) | Lance le MCP officiel sur le clone concerné et appelle `compile`. |
| `commit_workspace_changes` | `workspace_id` | Vérifie branche, fichiers et index, puis crée un commit Git **local**. |
| `push_git_commits` | `workspace_id` | Pousse la branche ticket et vérifie le SHA sur le remote. |
| `delete_workspace` | `workspace_id` | Supprime le clone temporaire ; l'absence du clone est acceptée. |

**Convention :** `workspace_id` a la forme `DBT-9011-<32 caractères hexadécimaux>`. Un même ticket peut avoir plusieurs workspaces. Les chemins de fichiers sont relatifs à la racine du projet, par exemple `models/staging/ecommerce/stg_orders.sql`.

**Limites actuelles :** le commit n'impose pas techniquement une preuve de compilation. L'orchestrateur doit vérifier `compile_workspace.success` avant de committer ; la détection d'erreur de compilation repose encore en partie sur le texte renvoyé par le MCP officiel. Le push actuel refuse une branche distante préexistante et ne fait pas de force push. Ne pas exposer ces outils d'écriture à des clients non autorisés.

## 3. Prérequis

### Exécution locale Windows / Git Bash

- Python **3.12** et `uv` (exemples : `py -m uv`).
- Git installé, avec accès au dépôt GitHub cible.
- `dbt-mcp` officiel installé séparément, version **2.10.4**.
- Google Cloud CLI et authentification ADC pour les opérations BigQuery.
- Un `profiles.yml` dbt compatible avec le projet cible.

### Docker

- Docker Desktop avec moteur Linux démarré.
- Accès aux index Python pendant la construction, avec chaîne TLS approuvée.

## 4. Variables d'environnement

| Variable | Obligatoire | Exemple / rôle |
|---|---|---|
| `DBT_REPOSITORY_URL` | **Oui** au démarrage | `https://github.com/AymenDataneng/dbt_bigquery-Viseo.git` ; dépôt Git cible. |
| `DBT_BASE_BRANCH` | Non | `main` par défaut. |
| `DBT_PROFILES_DIR` | Pour compiler | Dossier contenant `profiles.yml`, par exemple `$HOME/.dbt`. |
| `DBT_PROJECT_DIR` | Définie automatiquement pour `compile_workspace` | Chemin du clone temporaire ; **ne pas figer sur un ancien projet**. |
| `DBT_MCP_ENABLE_DBT_CLI` | Définie automatiquement pour `compile_workspace` | `true`. |
| `GOOGLE_CLOUD_PROJECT` | Selon l'environnement GCP | `practice-modern-data-platform` ; n'est pas le substitut du champ `project` du profil dbt. |
| `PORT` | Cloud Run | `8080` ; l'entrypoint actuel utilise le port 8080. |

`DBT_REPOSITORY_URL` n'est pas un token. Les identifiants GitHub et Google Cloud doivent être fournis **séparément**, sans être intégrés à l'URL ou au code source.

### Exemple Git Bash

```bash
cd ~/dbt-mcp
export DBT_REPOSITORY_URL="https://github.com/AymenDataneng/dbt_bigquery-Viseo.git"
export DBT_BASE_BRANCH="main"
export DBT_PROFILES_DIR="$HOME/.dbt"
```

Ces `export` ne persistent que dans le terminal courant. `server.py` exige `DBT_REPOSITORY_URL` dès l'import.

## 5. Installation et exécution locale

```bash
cd ~/dbt-mcp
py -m uv sync --frozen
```

Le package officiel dbt Labs est **indépendant** du projet Python :

```bash
py -m uv tool install "dbt-mcp==2.10.4" --python 3.12
export PATH="$HOME/.local/bin:$PATH"
which dbt-mcp
```

Ne pas ajouter `dbt-mcp` aux dépendances `pyproject.toml` de l'application : les versions actuellement utilisées entrent en conflit sur le SDK `mcp`.

Vérifier dbt et le serveur :

```bash
py -m uv run dbt --version
py -m uv run python -m py_compile server.py
py -m uv run python server.py
```

Le serveur HTTP écoute sur **`http://localhost:8080/mcp`** (transport Streamable HTTP). Arrêter avec `Ctrl+C`.

### Tester la découverte des outils via HTTP

Dans un **deuxième terminal**, avec le serveur toujours actif :

```bash
cd ~/dbt-mcp
py -m uv run python -c "
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    async with streamable_http_client('http://localhost:8080/mcp') as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print('Total tools:', len(tools.tools))
            for tool in tools.tools:
                print('-', tool.name)

asyncio.run(main())
"
```

**Attendu :** `Total tools: 9`. Le SDK utilisé ici retourne deux flux (`read`, `write`), pas trois.

## 6. Configuration dbt / BigQuery

Le `dbt_project.yml` du dépôt de démonstration déclare :

```yaml
name: dbt_viseo
profile: dbt_viseo
model-paths: ["models"]
```

Il faut donc un profil **`dbt_viseo`** dans le `profiles.yml` local, sans modifier le dépôt du collègue. Exemple de configuration de **développement**, à adapter à un projet et à un dataset explicitement autorisés :

```yaml
dbt_viseo:
  target: dev
  outputs:
    dev:
      type: bigquery
      method: oauth
      project: practice-modern-data-platform
      dataset: DBT_practice_staging
      threads: 4
      location: EU
      priority: interactive
```

`location: EU` a été observé dans le `dbt debug` local ; pour un autre dataset, vérifier sa localisation avec `bq show`. Le fichier se place normalement dans `~/.dbt/profiles.yml` et **ne doit pas être commité**.

Sur un poste de développement :

```bash
gcloud auth application-default login
py -m uv run dbt debug \
  --project-dir "$DBT_PROJECT_DIR" \
  --profiles-dir "$DBT_PROFILES_DIR"
```

Pour cette commande manuelle, définir d'abord `DBT_PROJECT_DIR` sur le clone que l'on souhaite tester. En revanche, `compile_workspace` définit ce chemin lui-même pour son sous-processus officiel.

La compilation a été validée localement sur `stg_orders` et `stg_mcp_test`. **Compiler n'est pas exécuter `dbt run`** et ne garantit pas la validité fonctionnelle des données.

## 7. Docker : construire et lancer

### Construire l'image

```bash
docker build -t dbt-mcp:local .
```

Le Dockerfile actuel part de `python:3.12-slim`, installe Git et `uv`, exécute `uv sync --frozen --no-dev`, puis installe `dbt-mcp==2.10.4` dans `/opt/dbt-mcp-official`. Le `PATH` expose les deux environnements.

### Certificat Netskope en environnement d'entreprise

Sur le poste de développement testé, une inspection HTTPS empêchait `pip` d'accéder à PyPI. Le build local a réussi après installation d'un **certificat public Netskope** approuvé par l'entreprise dans le magasin de confiance Linux, avant les téléchargements Python.

Le Dockerfile local utilise :

```dockerfile
COPY netskope-ca.pem /usr/local/share/ca-certificates/netskope-ca.crt
RUN update-ca-certificates
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
ENV REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt
ENV UV_NATIVE_TLS=true
```

Le fichier `netskope-ca.pem` est **local et ignoré par Git**. Un collègue qui construit l'image doit disposer d'un certificat approuvé par son environnement, ou adapter le Dockerfile pour un réseau qui n'utilise pas Netskope. **Ne pas désactiver la vérification TLS** et ne pas supposer que le build Cloud Build disposera de ce fichier ignoré.

### Vérifier les composants

```bash
docker run --rm dbt-mcp:local dbt --version
MSYS_NO_PATHCONV=1 docker run --rm dbt-mcp:local \
  /opt/dbt-mcp-official/bin/python -c \
  "import dbt_mcp; print('Official dbt MCP import OK')"
```

`MSYS_NO_PATHCONV=1` évite que Git Bash transforme `/opt/...` en chemin Windows.

### Démarrer le serveur Docker

```bash
docker run --rm \
  --name dbt-mcp-test \
  -p 8080:8080 \
  -e DBT_REPOSITORY_URL="https://github.com/AymenDataneng/dbt_bigquery-Viseo.git" \
  -e DBT_BASE_BRANCH="main" \
  dbt-mcp:local
```

Tester ensuite l'endpoint avec le client MCP HTTP de la section 5. **La découverte des neuf outils ne prouve pas que les accès GitHub privé ou BigQuery sont disponibles dans le conteneur.**

Pour tester la compilation en conteneur, il faudra en plus monter ou fournir un profil autorisé et des credentials adaptés ; ne jamais intégrer ces secrets dans l'image.

## 8. Workflow type

1. `create_workspace(ticket_id="DBT-9011")` → retourne un `workspace_id`.
2. `pull_workspace(workspace_id)` → met à jour la branche si possible.
3. `list_dbt_files` / `get_dbt_file_content` → inspectent les modèles.
4. `write_dbt_file_content` → écrit les modifications sous `models/`.
5. `compile_workspace(workspace_id, node_selection="stg_mcp_test")` → compile le modèle concerné.
6. **Vérifier réellement le résultat** avant toute publication.
7. `commit_workspace_changes(workspace_id)` → commit local.
8. `push_git_commits(workspace_id)` → création de la branche distante et contrôle du SHA.
9. `delete_workspace(workspace_id)` → nettoyage, y compris sur le chemin d'échec lorsque les changements peuvent être abandonnés.

**Exemple testé :** ticket `DBT-9011`, commit `43d577c82aef3dea123e48f0a025d54d216fed35`, branche distante `DBT-9011`. La suppression réelle a été testée séparément avec `DBT-9012`.

### Protections et compromis

- Les opérations de fichiers sont limitées à `models/` et aux extensions SQL/YAML.
- Le commit vérifie la branche et l'index Git, puis n'ajoute que les fichiers autorisés.
- Le push vérifie la branche, la propreté du workspace, l'URL du remote et le SHA distant ; il n'utilise pas `--force`.
- **Pas de preuve de compilation cryptographique obligatoire** : le contrôle de l'ordre `compile → commit` est actuellement confié à l'orchestrateur.
- Le push refuse une branche distante déjà existante ; la reprise ou les pushes multiples restent à concevoir.
- La vérification distante n'effectue pas encore les tentatives répétées du MCP Dataform de référence.

## 9. Cloud Run : état et prérequis

**Non déployé à ce stade.** Projet GCP préparé : `practice-modern-data-platform`. Les API Cloud Run, Cloud Build, Artifact Registry et Secret Manager sont activées.

Compte de service créé :

```text
dbt-mcp-sa@practice-modern-data-platform.iam.gserviceaccount.com
```

L'attribution de `roles/bigquery.jobUser` a **échoué** car le compte utilisateur ne dispose pas de `resourcemanager.projects.setIamPolicy`. Un administrateur doit attribuer les droits nécessaires, ainsi que les accès aux datasets sources et au secret GitHub, avec le principe du moindre privilège.

À prévoir avant un workflow complet :

1. **Image reproductible dans Cloud Build** : le certificat Netskope local ignoré par Git ne sera pas présent par défaut ; adapter le build à la chaîne de confiance du service de build.
2. **GitHub privé** : fournir un jeton ou une identité GitHub à permissions minimales via Secret Manager et un mécanisme Git non interactif. Ne pas inscrire le token dans `DBT_REPOSITORY_URL`.
3. **BigQuery** : utiliser l'identité Cloud Run (ADC) et un profil `dbt_viseo` fourni au runtime, pas un `profiles.yml` personnel.
4. **Accès HTTP** : protéger le service par IAM ; ne pas exposer les outils de commit/push publiquement.
5. **Stockage des workspaces** : `/tmp` est éphémère et propre à chaque instance. Même avec `--max-instances=1` et `--concurrency=1`, les workspaces peuvent disparaître au redémarrage. Une stratégie durable ou un workflow transactionnel est nécessaire avant usage fiable multi-requêtes.
6. **Port** : le code actuel écoute sur `8080` ; aligner l'entrypoint avec le `PORT` fourni par Cloud Run si cette valeur change.
7. **Validation** : tester de bout en bout les neuf outils à distance, pas seulement `list_tools`.

Un déploiement HTTP privé peut être testé avant l'intégration Google ADK, mais **ne pas considérer le workflow Git/dbt opérationnel sur Cloud Run avant les tests d'authentification et de persistance**.

## 10. Dépannage rapide

| Symptôme | Cause probable / action |
|---|---|
| `DBT_REPOSITORY_URL environment variable must be set` | Définir la variable dans le shell, Docker (`-e KEY=value`) ou Cloud Run. |
| `Could not find profile named 'dbt_viseo'` | Ajouter le profil dans le `profiles.yml` du runtime, hors Git. |
| `dbt-mcp: program not found` | Installer le MCP officiel via `uv tool install`, puis ajouter son répertoire au `PATH`. |
| Conflit `mcp==1.x` / `mcp>=2.x` | Conserver les deux environnements Python isolés. |
| `ValueError: expected 3, got 2` avec le client HTTP | Déstructurer `(read, write)` pour le SDK utilisé. |
| Chemin `/opt/...` converti en `C:/Program Files/Git/...` | Préfixer la commande Docker par `MSYS_NO_PATHCONV=1`. |
| `CERTIFICATE_VERIFY_FAILED` dans Docker | Installer l'autorité de confiance de l'entreprise ; ne pas désactiver TLS. |
| `WinError 5` à la suppression d'un clone | Certains fichiers Git Windows sont en lecture seule ; la fonction de nettoyage gère ce cas. |
| `setIamPolicy access denied` | Demander à un administrateur GCP les bindings IAM requis. |
| `compile_workspace.success=True` mais erreur dans le texte | Ne pas autoriser le commit ; la détection textuelle actuelle doit être fiabilisée. |

## 11. Sécurité et collaboration

- Ne jamais versionner `.env`, `profiles.yml`, les credentials Google Cloud, les tokens GitHub, ni les certificats propres à l'environnement local.
- Le dépôt dbt cible peut appartenir à un collègue ; les droits GitHub de lecture/écriture restent nécessaires pour les opérations correspondantes.
- Les exemples utilisent `dbt_bigquery-Viseo` pour les tests, mais `DBT_REPOSITORY_URL` rend le serveur configurable pour un autre dépôt dbt compatible.
- Les commandes `commit_workspace_changes`, `push_git_commits` et `delete_workspace` ont des effets réels : les appeler uniquement sur un workspace prévu pour ce traitement.

---

**Résumé :** le serveur est fonctionnel en local et joignable via Docker/HTTP. La prochaine étape est de finaliser les identités GitHub/BigQuery et la stratégie de workspaces avant de déployer et tester Cloud Run, puis de connecter Google ADK.
