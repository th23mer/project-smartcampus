"""Tests simulés et essai local facultatif via BGE_M3_ONNX_DIR (pytest -s)."""

import math
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from app.rag.bge_m3 import BgeM3Embedder
from app.rag.pipeline import Embedder, ExtractedDocument, PipelineContractError


class FakeTokenizer:
    truncate = True
    pad = True

    def no_truncation(self):
        self.truncate = False

    def no_padding(self):
        self.pad = False

    def encode(self, text, *, add_special_tokens):
        assert not self.pad
        ids = list(map(ord, text))
        if add_special_tokens:
            ids = [0, *ids, 2]
        return SimpleNamespace(ids=ids[:8192] if self.truncate else ids)


def test_order_dimension_normalization_and_queries():
    def run(outputs, inputs):
        assert outputs == ["sentence_embedding"]
        ids = inputs["input_ids"]
        assert ids.dtype == np.int64
        assert inputs["attention_mask"].tolist() == [[1, 1, 1]]
        assert ids.tolist() in ([[0, 65, 2]], [[0, 66, 2]])
        dense = np.zeros((1, 1024), dtype=np.float32)
        dense[0, :2] = [3, 4] if ids[0, 1] == 65 else [0, -2]
        return [dense]

    model = BgeM3Embedder(FakeTokenizer(), SimpleNamespace(run=run))
    assert isinstance(model, Embedder)
    assert model.embed([]) == []
    a = [0.6, 0.8] + [0.0] * 1022
    b = [0.0, -1.0] + [0.0] * 1022
    assert model.embed(["B", "A", "B"]) == [b, a, b]
    assert model.embed(["A"], is_query=True) == [a]


@pytest.mark.parametrize(
    "dense",
    [np.ones((1, 768)), np.ones((2, 1024)), np.zeros((1, 1024)), np.full((1, 1024), np.nan)],
)
def test_invalid_output(dense):
    session = Mock()
    session.run.return_value = [dense]
    with pytest.raises(PipelineContractError):
        BgeM3Embedder(FakeTokenizer(), session).embed(["A"])


def test_special_tokens_and_no_truncation():
    session = Mock()
    session.run.return_value = [np.ones((1, 1024))]
    model = BgeM3Embedder(FakeTokenizer(), session)
    chunks = model.chunker(4).chunk(ExtractedDocument("AB CD", "text/plain"))
    assert [(chunk.content, chunk.token_count) for chunk in chunks] == [("AB", 4), ("CD", 4)]
    with pytest.raises(ValueError):
        model.chunker(8193)
    with pytest.raises(PipelineContractError, match="8193"):
        model.embed(["A" * 8191])
    session.run.assert_not_called()
    model.embed(["A" * 8190])
    assert session.run.call_args.args[1]["input_ids"].shape == (1, 8192)


def test_real_bge_m3():
    directory = os.getenv("BGE_M3_ONNX_DIR")
    if not directory:
        pytest.skip("BGE_M3_ONNX_DIR absent (essai réel facultatif)")
    model = BgeM3Embedder.from_local(Path(directory))
    assert model.count_tokens("") == 2
    with pytest.raises(PipelineContractError, match="8193"):
        model.embed([" test" * 8191])
    passages = [
        "Le dossier de candidature doit contenir une copie du baccalauréat "
        "et une pièce d’identité.",
        "Les cours du soir commencent à 18 h.",
    ]
    question = "Quels papiers dois-je fournir pour m’inscrire ?"
    vectors = model.embed(passages)
    (query,) = model.embed([question], is_query=True)
    scores = {
        label: math.sumprod(query, vector) for label, vector in zip("AB", vectors, strict=True)
    }
    ranking = sorted(scores, key=scores.__getitem__, reverse=True)
    print(f"Cosinus : {scores} ; classement : {ranking}")
