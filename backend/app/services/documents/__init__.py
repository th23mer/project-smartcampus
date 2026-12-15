"""Documents officiels de l'établissement (epic SA-39).

- `core.py` (SA-42) : enregistrer les fichiers importés (stockage MinIO) et leurs informations
  (titre, catégorie, formation associée, version, statut de publication) dans PostgreSQL ;
- `changes.py` (SA-48) : enregistrer chaque changement (`job` + `sync_job`) pour le worker.

Les modules sont importés directement (`from app.services.documents.core import ...`) : ce
fichier n'importe rien pour éviter les dépendances circulaires entre services.
"""
