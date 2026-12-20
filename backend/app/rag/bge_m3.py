"""BGE-M3 dense sur CPU. Installer avec `uv sync --extra bge-m3`.

Passer à from_local le dossier onnx/ de la révision indiquée ci-dessous.
Le chargement et l'inférence ne font aucun accès réseau.
"""

import hashlib
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.rag.chunking import DocumentChunker
from app.rag.pipeline import PipelineContractError, check_embeddings

_SHA256 = {
    "model.onnx": "f84251230831afb359ab26d9fd37d5936d4d9bb5d1d5410e66442f630f24435b",
    "model.onnx_data": "1eebfb28493f67bba03ce0ef64bfdc7fc5a3bd9d7493f818bb1d78cd798416b4",
    "Constant_7_attr__value": "cdf16f72c5d07b36484056e601ed9687f78477e5d85cee85a34f2406b7fb5906",
    "tokenizer.json": "6710678b12670bc442b99edc952c4d996ae309a7020c1fa0096dd245c2faf790",
}


class BgeM3Embedder:
    model_name = "BAAI/bge-m3"
    model_revision = "5617a9f61b028005a4858fdac845db406aefb181"
    dimension = 1024
    max_input_tokens = 8192
    counter_version = f"bge-m3-{model_revision}"
    chunk_tokens = 512
    chunker_version = DocumentChunker.version(chunk_tokens, counter_version)

    @classmethod
    def from_local(cls, directory: Path) -> "BgeM3Embedder":
        import onnxruntime
        from tokenizers import Tokenizer

        for name, expected in _SHA256.items():
            with (directory / name).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise PipelineContractError(f"{name} incompatible avec {cls.model_revision}.")
        tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        session = onnxruntime.InferenceSession(
            str(directory / "model.onnx"), providers=["CPUExecutionProvider"]
        )
        return cls(tokenizer, session)

    def __init__(self, tokenizer: Any, session: Any) -> None:
        tokenizer.no_truncation()
        tokenizer.no_padding()
        self._tokenizer = tokenizer
        self._session = session

    def _ids(self, text: str) -> list[int]:
        return self._tokenizer.encode(text, add_special_tokens=True).ids

    def count_tokens(self, text: str) -> int:
        return len(self._ids(text))

    def chunker(self, max_tokens: int = 8192) -> DocumentChunker:
        if max_tokens > self.max_input_tokens:
            raise ValueError("Budget supérieur à la capacité de BGE-M3.")
        return DocumentChunker(self.count_tokens, max_tokens, counter_version=self.counter_version)

    def embed(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """BGE-M3 encode questions et passages sans préfixe, avec la même sortie dense."""
        import numpy as np

        vectors = []
        for index, text in enumerate(texts):
            ids = self._ids(text)
            if len(ids) > self.max_input_tokens:
                raise PipelineContractError(
                    f"Texte {index} : {len(ids)} jetons, maximum {self.max_input_tokens}."
                )
            # Un texte à la fois pour borner la mémoire et éviter le remplissage.
            inputs = np.asarray([ids], dtype=np.int64)
            (dense,) = self._session.run(
                ["sentence_embedding"],
                {"input_ids": inputs, "attention_mask": np.ones_like(inputs)},
            )
            if dense.shape != (1, self.dimension):
                raise PipelineContractError(f"Dimensions BGE-M3 inattendues : {dense.shape}.")
            vector = dense[0].tolist()
            norm = math.hypot(*vector)
            if not math.isfinite(norm) or norm == 0:
                raise PipelineContractError(f"Texte {index} : norme invalide.")
            vectors.append([value / norm for value in vector])
        check_embeddings(texts, vectors, dimension=self.dimension, normalized=True)
        return vectors
