# Makefile — API serverless « words » (API Gateway + Lambda + DynamoDB)
#
# Toutes les variables peuvent être surchargées :
#   make deploy ENVIRONMENT=prod AWS_REGION=eu-west-3 AWS_PROFILE=aaksp

SHELL := /bin/bash
.DEFAULT_GOAL := help

PROJECT_NAME ?= words-api
ENVIRONMENT  ?= dev
AWS_REGION   ?= eu-west-1
AWS_PROFILE  ?= aaksp

STACK_NAME    ?= $(PROJECT_NAME)-$(ENVIRONMENT)
FUNCTION_NAME  = $(PROJECT_NAME)-$(ENVIRONMENT)-handler

AWS = aws --region $(AWS_REGION) $(if $(AWS_PROFILE),--profile $(AWS_PROFILE),)

# Variables évaluées paresseusement : les appels AWS ne sont faits que si la
# cible en a besoin (« make help » ou « make test » fonctionnent sans credentials).
ACCOUNT_ID       = $(shell $(AWS) sts get-caller-identity --query Account --output text)
ARTIFACT_BUCKET ?= $(PROJECT_NAME)-artifacts-$(ACCOUNT_ID)
API_URL          = $(shell $(AWS) cloudformation describe-stacks --stack-name $(STACK_NAME) --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)

# Paramètres des commandes d'exemple
WORD  ?= bonjour
LIMIT ?= 50

# Paramètres de la pipeline (make bootstrap-ci)
GITHUB_ORG          ?= aaksp66
GITHUB_REPO         ?= tp_rattrapages_amazon_wzb_service
CREATE_OIDC_PROVIDER ?= true

.PHONY: help install lint test bootstrap package deploy outputs post get smoke logs \
        bootstrap-ci destroy destroy-bucket clean

help: ## Affiche cette aide
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

## --- Développement -----------------------------------------------------------

install: ## Installe les dépendances de développement (boto3, cfn-lint)
	python3 -m pip install -r requirements-dev.txt

lint: ## Valide les templates CloudFormation (cfn-lint) et compile le code Python
	cfn-lint infra/*.yaml --ignore-checks W3002
	python3 -m compileall -q src tests scripts

test: ## Lance les tests unitaires
	python3 -m unittest discover -s tests -v

## --- Déploiement -------------------------------------------------------------

bootstrap: ## Crée le bucket S3 d'artefacts (à faire une seule fois par compte)
	@if $(AWS) s3api head-bucket --bucket $(ARTIFACT_BUCKET) 2>/dev/null; then \
		echo "Le bucket $(ARTIFACT_BUCKET) existe déjà."; \
	else \
		echo "Création du bucket $(ARTIFACT_BUCKET)..."; \
		$(AWS) s3 mb s3://$(ARTIFACT_BUCKET) && \
		$(AWS) s3api put-public-access-block --bucket $(ARTIFACT_BUCKET) \
			--public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true; \
	fi

package: ## Package le code Lambda et envoie le template sur S3
	@mkdir -p build
	$(AWS) cloudformation package \
		--template-file infra/template.yaml \
		--s3-bucket $(ARTIFACT_BUCKET) \
		--s3-prefix $(STACK_NAME) \
		--output-template-file build/packaged.yaml

deploy: package ## Déploie ou met à jour la stack, puis affiche les sorties
	$(AWS) cloudformation deploy \
		--template-file build/packaged.yaml \
		--stack-name $(STACK_NAME) \
		--capabilities CAPABILITY_IAM \
		--parameter-overrides ProjectName=$(PROJECT_NAME) Environment=$(ENVIRONMENT) \
		--no-fail-on-empty-changeset
	@$(MAKE) --no-print-directory outputs

outputs: ## Affiche les sorties de la stack (URL de l'API, table, fonction)
	$(AWS) cloudformation describe-stacks --stack-name $(STACK_NAME) \
		--query "Stacks[0].Outputs" --output table

## --- Utilisation de l'API ----------------------------------------------------

post: ## Envoie un mot à l'API : make post WORD=bonjour
	@curl -sS -X POST "$(API_URL)" \
		-H "Content-Type: application/json" \
		-d '{"word": "$(WORD)"}' \
		-w "\nHTTP %{http_code}\n"

get: ## Liste les mots enregistrés : make get LIMIT=10
	@curl -sS "$(API_URL)?limit=$(LIMIT)" -w "\nHTTP %{http_code}\n"

smoke: ## Test de bout en bout sur l'API déployée
	python3 scripts/smoke_test.py "$(API_URL)"

logs: ## Suit les logs CloudWatch de la Lambda
	$(AWS) logs tail /aws/lambda/$(FUNCTION_NAME) --follow --since 10m

## --- Pipeline (bonus) --------------------------------------------------------

bootstrap-ci: ## Crée le rôle OIDC pour GitHub Actions : make bootstrap-ci GITHUB_ORG=x GITHUB_REPO=y
	@test -n "$(GITHUB_ORG)" -a -n "$(GITHUB_REPO)" || { \
		echo "Usage : make bootstrap-ci GITHUB_ORG=<org> GITHUB_REPO=<repo>"; exit 1; }
	$(AWS) cloudformation deploy \
		--template-file infra/github-oidc.yaml \
		--stack-name $(PROJECT_NAME)-github-oidc \
		--capabilities CAPABILITY_NAMED_IAM \
		--parameter-overrides ProjectName=$(PROJECT_NAME) GitHubOrg=$(GITHUB_ORG) \
			GitHubRepo=$(GITHUB_REPO) CreateOIDCProvider=$(CREATE_OIDC_PROVIDER) \
		--no-fail-on-empty-changeset
	@echo "ARN du rôle à mettre dans le secret GitHub AWS_ROLE_ARN :"
	@$(AWS) cloudformation describe-stacks --stack-name $(PROJECT_NAME)-github-oidc \
		--query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text

## --- Nettoyage ---------------------------------------------------------------

destroy: ## Supprime la stack (Lambda, API, table DynamoDB et ses données)
	$(AWS) cloudformation delete-stack --stack-name $(STACK_NAME)
	$(AWS) cloudformation wait stack-delete-complete --stack-name $(STACK_NAME)

destroy-bucket: ## Supprime le bucket S3 d'artefacts
	$(AWS) s3 rb s3://$(ARTIFACT_BUCKET) --force

clean: ## Supprime les fichiers générés localement
	rm -rf build .pytest_cache
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
