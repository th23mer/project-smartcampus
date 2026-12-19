"""Candidat au rôle de modèle d'embedding, enregistré **inactif**.

Le choix du modèle revient à E4 (SA-45). `BAAI/bge-m3` (multilingue, 1024 dimensions, licence
MIT) est le candidat ; `provisoire-sa18` n'est pas une vraie révision : cette ligne ne doit jamais
être activée. SA-45 enregistrera le modèle retenu avec sa révision réelle. D'ici là, aucun
modèle n'est actif et les jobs d'indexation attendent en file.
"""

from __future__ import annotations

EMBEDDING_MODEL: dict = {
    "name": "BAAI/bge-m3",
    "revision": "provisoire-sa18",
    "dimension": 1024,
    "distance": "cosine",
    "max_input_tokens": 8192,
    "is_active": False,
}
