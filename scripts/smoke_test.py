#!/usr/bin/env python3
"""Test de fumée de bout en bout sur l'API déployée.

Usage : python3 scripts/smoke_test.py https://xxxx.execute-api.<region>.amazonaws.com/words

Étapes :
1. POST d'un mot unique  -> 201 attendu ;
2. POST d'un corps invalide -> 400 attendu ;
3. GET paginé jusqu'à retrouver le mot -> prouve qu'il est bien dans DynamoDB.

Code de sortie 0 si tout passe, 1 sinon (utilisable dans une pipeline).
"""
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

MAX_PAGES = 200


def call(method, url, payload=None):
    """Envoie une requête JSON et retourne ``(status, corps décodé)``."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        try:
            return err.code, json.loads(raw)
        except json.JSONDecodeError:
            return err.code, {"raw": raw}


def fail(message):
    print(f"ECHEC : {message}")
    sys.exit(1)


def main():
    if len(sys.argv) != 2 or not sys.argv[1].startswith(("http://", "https://")):
        print(__doc__)
        sys.exit(2)
    url = sys.argv[1].rstrip("/")
    word = f"smoke-{int(time.time())}"

    status, body = call("POST", url, {"word": word})
    if status != 201 or body.get("count") != 1:
        fail(f"POST /words attendu 201, reçu {status} : {body}")
    print(f"OK  POST /words -> 201 ({word})")

    status, body = call("POST", url, {})
    if status != 400:
        fail(f"POST invalide attendu 400, reçu {status} : {body}")
    print("OK  POST invalide -> 400")

    token = None
    for _ in range(MAX_PAGES):
        query = {"limit": "100"}
        if token:
            query["nextToken"] = token
        status, body = call("GET", f"{url}?{urllib.parse.urlencode(query)}")
        if status != 200:
            fail(f"GET /words attendu 200, reçu {status} : {body}")
        if any(item.get("word") == word for item in body.get("items", [])):
            print("OK  GET /words -> le mot est présent dans DynamoDB")
            return
        token = body.get("nextToken")
        if not token:
            break
    fail(f"le mot '{word}' est introuvable via GET /words")


if __name__ == "__main__":
    main()
