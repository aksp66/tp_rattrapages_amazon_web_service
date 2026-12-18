# API serverless « words » — AWS Lambda, API Gateway, DynamoDB

TP Rattrapage Amazon Web Services : une API serverless qui enregistre dans **DynamoDB** les mots envoyés sur son endpoint. L'infrastructure est entièrement décrite en **CloudFormation** et déployable avec une seule commande `make`.

## Architecture

```
                 HTTPS                    invoque                    PutItem / Scan
  Client  ───────────────►  API Gateway  ───────────►  AWS Lambda  ──────────────────►  DynamoDB
 (curl, app)               (HTTP API)                  (Python 3.12)                    (table words)
                          POST /words                       │
                          GET  /words                       ▼
                                                      CloudWatch Logs

  IAM : la Lambda s'exécute avec un rôle limité à PutItem / BatchWriteItem / Scan
        sur CETTE table, et API Gateway n'a le droit d'invoquer QUE cette fonction.
```

| Service | Rôle | Ressource CloudFormation |
| --- | --- | --- |
| **API Gateway** (HTTP API) | Expose les routes `POST /words` et `GET /words` | `AWS::ApiGatewayV2::*` |
| **Lambda** | Valide la requête et lit/écrit dans DynamoDB | `AWS::Lambda::Function` |
| **DynamoDB** | Stocke les mots (clé `id`, facturation à la demande) | `AWS::DynamoDB::Table` |
| **IAM** | Rôle d'exécution de la Lambda en moindre privilège | `AWS::IAM::Role` |
| **CloudWatch Logs** | Logs de la Lambda et de l'API (rétention 14 jours) | `AWS::Logs::LogGroup` |

## Structure du dépôt

```
.
├── src/handler.py                # Code de la Lambda (documenté)
├── tests/test_handler.py         # Tests unitaires (DynamoDB simulé)
├── infra/
│   ├── template.yaml             # Stack applicative : DynamoDB + IAM + Lambda + API Gateway
│   └── github-oidc.yaml          # (bonus) rôle IAM pour GitHub Actions via OIDC
├── scripts/smoke_test.py         # Test de bout en bout sur l'API déployée
├── .github/workflows/deploy.yml  # (bonus) pipeline CI/CD
├── Makefile                      # Toutes les commandes (make help)
└── requirements-dev.txt          # boto3, cfn-lint
```

## 0. Créer et sécuriser le compte AWS

1. Allez sur <https://aws.amazon.com> → **Créer un compte AWS**. Il faut une adresse e-mail, une carte bancaire (vérification) et un numéro de téléphone. Vérifiez les conditions du niveau gratuit (*Free Tier*) en vigueur au moment de l'inscription.
2. **Sécurisez l'utilisateur root** : activez le MFA (console → *Security credentials*), puis ne l'utilisez plus au quotidien.
3. **Créez une alerte de budget** (console → *Billing* → *Budgets*), par exemple 5 USD, pour éviter toute surprise.
4. **Créez un utilisateur d'administration** dédié au TP (IAM Identity Center, ou à défaut un utilisateur IAM avec `AdministratorAccess` et MFA), et non les clés du compte root.
5. **Installez et configurez l'AWS CLI v2** :

   ```bash
   aws configure          # ou : aws configure sso
   aws sts get-caller-identity   # doit afficher votre compte
   ```

## 1. Démarrage rapide

Prérequis : AWS CLI v2 configurée, Python 3.12+, `make`, `curl`.

```bash
make install     # installe boto3 et cfn-lint
make test        # tests unitaires (aucun appel AWS)
make lint        # valide les templates CloudFormation
make bootstrap   # crée le bucket S3 d'artefacts (une seule fois)
make deploy      # package + déploiement de la stack, affiche l'URL de l'API
```

Tester l'API déployée :

```bash
make post WORD=bonjour     # POST /words
make get                   # GET  /words
make smoke                 # test de bout en bout automatisé
make logs                  # logs CloudWatch en direct
```

Options : `make deploy AWS_REGION=eu-west-3 AWS_PROFILE=mon-profil ENVIRONMENT=prod`. La liste complète des commandes est affichée par `make help`.

## 2. Référence de l'API

L'URL de base est affichée par `make deploy` (sortie `ApiUrl`) :
`https://<api-id>.execute-api.<région>.amazonaws.com/words`

### `POST /words` — enregistrer des mots

```bash
# un mot
curl -X POST "$API_URL" -H "Content-Type: application/json" -d '{"word": "bonjour"}'

# plusieurs mots (25 maximum par requête)
curl -X POST "$API_URL" -H "Content-Type: application/json" -d '{"words": ["bonjour", "monde"]}'
```

Réponse `201 Created` :

```json
{
  "message": "Mot(s) enregistré(s).",
  "count": 1,
  "items": [{"id": "3f0c…", "word": "bonjour", "createdAt": "2026-12-18T10:00:00+00:00"}]
}
```

### `GET /words` — lister les mots

Paramètres optionnels : `limit` (1 à 100, défaut 50) et `nextToken` (jeton renvoyé par la page précédente).

```bash
curl "$API_URL?limit=10"
```

La réponse contient `count`, `items` et, s'il reste des données, `nextToken`.

### Codes de réponse

| Code | Signification |
| --- | --- |
| 201 | Mot(s) enregistré(s) |
| 200 | Liste renvoyée |
| 400 | Requête invalide (JSON incorrect, mot vide ou de plus de 100 caractères, `limit` hors bornes…). Le champ `error` précise la cause. |
| 404 | Route inconnue |
| 429 | Limite de débit dépassée (10 req/s, rafale de 20) |
| 500 | Erreur interne (détails uniquement dans CloudWatch) |

## 3. Choix de conception

- **HTTP API plutôt que REST API** : moins chère, plus simple, avec déploiement automatique (`AutoDeploy`) et CORS natif. Une REST API serait préférable pour des clés d'API, des plans d'usage ou la validation de modèles.
- **DynamoDB en `PAY_PER_REQUEST`** : aucun dimensionnement, coût nul sans trafic. Chiffrement activé ; sauvegarde *point-in-time* activée en `prod`.
- **Clé `id` (UUID)** : chaque envoi crée un enregistrement, doublons autorisés. Pour dédoublonner, prendre `word` comme clé et ajouter une condition `attribute_not_exists`.
- **Moindre privilège IAM** : le rôle de la Lambda n'autorise que `PutItem`, `BatchWriteItem` et `Scan` sur la table du projet, en plus de l'écriture de logs. La permission d'invocation est limitée à cette API et à la route `/words`.
- **`GET /words` utilise un `Scan`** : acceptable pour un TP et un petit volume. En production, on ajouterait un index secondaire (GSI) pour requêter par date ou par mot.
- **Validation d'entrée** : types, longueur, nombre de mots, jeton de pagination vérifié (un client ne peut pas forger une clé arbitraire).
- **Pas de dépendance à empaqueter** : `boto3` est fourni par le runtime Lambda, le code se déploie tel quel.
- **Suppression** : la table est supprimée avec la stack (`DeletionPolicy: Delete`) pour faciliter le nettoyage du TP. En production réelle, passer à `Retain`.
- **CORS ouvert (`*`)** : pratique pour tester depuis un navigateur. À restreindre à votre domaine en production. L'API n'a pas d'authentification (voir « Pistes d'amélioration »).

## 4. Pipeline CI/CD avec GitHub Actions (bonus)

Le workflow `.github/workflows/deploy.yml` :

- sur **pull request** : `make lint` et `make test` ;
- sur **push vers `main`** : lint, tests, puis `make bootstrap`, `make deploy` et `make smoke`.

L'authentification se fait par **OIDC** : GitHub obtient des identifiants AWS temporaires, sans clé d'accès enregistrée dans les secrets.

Mise en place (une seule fois) :

```bash
# 1. Créer le rôle IAM de déploiement, restreint à votre dépôt et à la branche main
make bootstrap-ci GITHUB_ORG=<votre-utilisateur-github> GITHUB_REPO=<nom-du-depot>
#    Si le fournisseur OIDC GitHub existe déjà dans le compte : ajouter CREATE_OIDC_PROVIDER=false

# 2. Dans GitHub : Settings → Secrets and variables → Actions → New repository secret
#    Nom : AWS_ROLE_ARN    Valeur : l'ARN affiché par la commande précédente
```

Adaptez `AWS_REGION` en haut du workflow si vous déployez ailleurs que `eu-west-1`. Les permissions du rôle (`infra/github-oidc.yaml`) sont limitées aux ressources préfixées `words-api-`, mais restent larges sur certaines actions ; à resserrer pour un usage réel.

## 5. Publier le dépôt sur GitHub

```bash
git init -b main
git add .
git commit -m "API serverless words : Lambda, API Gateway, DynamoDB"
git remote add origin git@github.com:<utilisateur>/<depot>.git
git push -u origin main
```

## 6. Nettoyage

```bash
make destroy          # supprime la stack et la table DynamoDB (données comprises)
make destroy-bucket   # supprime le bucket S3 d'artefacts
```

Si vous avez créé la stack de la pipeline : `aws cloudformation delete-stack --stack-name words-api-github-oidc`.
