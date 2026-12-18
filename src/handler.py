"""Fonction AWS Lambda de l'API « words ».

Cette fonction est invoquée par Amazon API Gateway (HTTP API, payload
format 2.0) et expose deux routes :

* ``POST /words`` : enregistre un ou plusieurs mots dans DynamoDB ;
* ``GET  /words`` : liste les mots enregistrés (avec pagination).

Variables d'environnement
-------------------------
TABLE_NAME : nom de la table DynamoDB (obligatoire)
LOG_LEVEL  : niveau de log Python (défaut : ``INFO``)

Format des requêtes
-------------------
``POST /words`` accepte l'un des deux corps JSON suivants ::

    {"word": "bonjour"}
    {"words": ["bonjour", "monde"]}

Chaque mot est stocké avec un identifiant unique (UUID) et sa date de
création (ISO 8601, UTC).
"""
from __future__ import annotations

import base64
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

import boto3
from botocore.exceptions import ClientError

LOGGER = logging.getLogger()
LOGGER.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# Limites de validation (protègent la table et le coût d'une requête).
MAX_WORDS_PER_REQUEST = 25  # 25 = taille maximale d'un BatchWriteItem
MAX_WORD_LENGTH = 100
DEFAULT_LIMIT = 50
MAX_LIMIT = 100

_table = None


class ValidationError(Exception):
    """Requête invalide : convertie en réponse HTTP 400."""


def _get_table():
    """Retourne la table DynamoDB (créée une seule fois par conteneur Lambda).

    La ressource boto3 est initialisée paresseusement pour que le module
    puisse être importé (et testé) sans credentials ni région AWS.
    """
    global _table
    if _table is None:
        _table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _table


def _response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    """Construit une réponse JSON au format attendu par API Gateway."""
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json; charset=utf-8"},
        "body": json.dumps(body, ensure_ascii=False),
    }


def _parse_json_body(event: dict[str, Any]) -> Any:
    """Décode le corps JSON de la requête (gère l'encodage base64)."""
    raw = event.get("body")
    if not raw:
        raise ValidationError("Le corps de la requête est vide.")
    if event.get("isBase64Encoded"):
        try:
            raw = base64.b64decode(raw).decode("utf-8")
        except ValueError as exc:  # binascii.Error et UnicodeDecodeError
            raise ValidationError("Le corps base64 est invalide.") from exc
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError("Le corps de la requête n'est pas un JSON valide.") from exc


def _extract_words(payload: Any) -> list[str]:
    """Valide le JSON reçu et retourne la liste des mots à enregistrer."""
    if not isinstance(payload, dict):
        raise ValidationError("Le corps doit être un objet JSON.")

    if "word" in payload:
        candidates = [payload["word"]]
    elif "words" in payload:
        candidates = payload["words"]
        if not isinstance(candidates, list):
            raise ValidationError("Le champ 'words' doit être une liste.")
    else:
        raise ValidationError("Le corps doit contenir 'word' ou 'words'.")

    if not candidates:
        raise ValidationError("Aucun mot à enregistrer.")
    if len(candidates) > MAX_WORDS_PER_REQUEST:
        raise ValidationError(
            f"Maximum {MAX_WORDS_PER_REQUEST} mots par requête."
        )

    words = []
    for candidate in candidates:
        if not isinstance(candidate, str):
            raise ValidationError("Chaque mot doit être une chaîne de caractères.")
        word = candidate.strip()
        if not word:
            raise ValidationError("Un mot ne peut pas être vide.")
        if len(word) > MAX_WORD_LENGTH:
            raise ValidationError(
                f"Un mot ne peut pas dépasser {MAX_WORD_LENGTH} caractères."
            )
        words.append(word)
    return words


def _parse_limit(value: str | None) -> int:
    """Valide le paramètre de requête ``limit``."""
    if value is None:
        return DEFAULT_LIMIT
    try:
        limit = int(value)
    except ValueError as exc:
        raise ValidationError("'limit' doit être un entier.") from exc
    if not 1 <= limit <= MAX_LIMIT:
        raise ValidationError(f"'limit' doit être compris entre 1 et {MAX_LIMIT}.")
    return limit


def _encode_token(last_evaluated_key: dict[str, Any]) -> str:
    """Encode la clé de pagination DynamoDB en jeton opaque pour le client."""
    raw = json.dumps(last_evaluated_key).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_token(token: str) -> dict[str, str]:
    """Décode et valide un jeton de pagination reçu du client."""
    try:
        key = json.loads(base64.urlsafe_b64decode(token.encode("ascii")))
    except ValueError as exc:  # base64, UTF-8 ou JSON invalide
        raise ValidationError("'nextToken' est invalide.") from exc
    if not (isinstance(key, dict) and set(key) == {"id"} and isinstance(key["id"], str)):
        raise ValidationError("'nextToken' est invalide.")
    return key


def create_words(event: dict[str, Any]) -> dict[str, Any]:
    """``POST /words`` : enregistre un ou plusieurs mots."""
    words = _extract_words(_parse_json_body(event))
    created_at = datetime.now(timezone.utc).isoformat()
    items = [
        {"id": str(uuid.uuid4()), "word": word, "createdAt": created_at}
        for word in words
    ]

    # batch_writer regroupe les écritures (BatchWriteItem) et gère les retries.
    with _get_table().batch_writer() as batch:
        for item in items:
            batch.put_item(Item=item)

    LOGGER.info("%d mot(s) enregistré(s)", len(items))
    return _response(
        201,
        {"message": "Mot(s) enregistré(s).", "count": len(items), "items": items},
    )


def list_words(event: dict[str, Any]) -> dict[str, Any]:
    """``GET /words`` : liste les mots (paramètres ``limit`` et ``nextToken``)."""
    params = event.get("queryStringParameters") or {}
    scan_kwargs: dict[str, Any] = {"Limit": _parse_limit(params.get("limit"))}
    if params.get("nextToken"):
        scan_kwargs["ExclusiveStartKey"] = _decode_token(params["nextToken"])

    result = _get_table().scan(**scan_kwargs)
    items = result.get("Items", [])
    body: dict[str, Any] = {"count": len(items), "items": items}
    if result.get("LastEvaluatedKey"):
        body["nextToken"] = _encode_token(result["LastEvaluatedKey"])
    return _response(200, body)


ROUTES = {
    "POST /words": create_words,
    "GET /words": list_words,
}


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Point d'entrée Lambda : route la requête et traduit les erreurs en HTTP."""
    route = ROUTES.get(event.get("routeKey", ""))
    if route is None:
        return _response(404, {"error": "Route introuvable."})

    try:
        return route(event)
    except ValidationError as exc:
        return _response(400, {"error": str(exc)})
    except ClientError:
        # Le détail de l'erreur AWS reste dans CloudWatch, jamais chez le client.
        LOGGER.exception("Erreur DynamoDB")
        return _response(500, {"error": "Erreur lors de l'accès à la base de données."})
    except Exception:  # pylint: disable=broad-except
        LOGGER.exception("Erreur inattendue")
        return _response(500, {"error": "Erreur interne du serveur."})
