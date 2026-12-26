"""Document indexing preserves point order and one-write semantics across batches."""

from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from app.services.vector_db import EMBEDDING_BATCH_SIZE, QdrantManager


def manager_with_mock_models() -> QdrantManager:
    """Exercise real point conversion without loading model weights or Qdrant."""
    manager = QdrantManager.__new__(QdrantManager)
    manager.client = Mock()
    manager.client.collection_exists.return_value = True
    manager._dense_model = Mock()
    manager._sparse_model = Mock()
    manager._dense_model.embed.side_effect = lambda texts: (
        np.array([float(text)]) for text in texts
    )
    manager._sparse_model.embed.side_effect = lambda texts: (
        SimpleNamespace(indices=np.array([int(text)]), values=np.array([0.5]))
        for text in texts
    )
    return manager


def test_chunk_batches_preserve_document_offsets_and_tenant() -> None:
    """A partial last batch must not overwrite earlier chunks."""
    manager = manager_with_mock_models()
    chunks = [{"text": str(i), "metadata": {"index": i}} for i in range(2 * EMBEDDING_BATCH_SIZE + 1)]
    manager.upsert_chunks(7, 42, chunks)
    for model in (manager.dense_model, manager.sparse_model):
        sizes = [len(call.args[0]) for call in model.embed.call_args_list]
        assert sizes == [EMBEDDING_BATCH_SIZE, EMBEDDING_BATCH_SIZE, 1]
    manager.client.upsert.assert_called_once()
    upload = manager.client.upsert.call_args.kwargs
    assert upload["collection_name"] == "org_docs_7"
    assert upload["wait"] is True
    assert len(upload["points"]) == len(chunks)
    for i, point in enumerate(upload["points"]):
        assert point.id == abs(hash(f"42_{i}")) % (2**63 - 1)
        assert point.payload == {**chunks[i], "document_id": 42}
        assert point.vector["dense"] == [float(i)]
        assert point.vector["sparse"].indices == [i]


def test_late_embedding_failure_does_not_upload_partial_document() -> None:
    """Fail before writing points when the last model batch errors."""
    manager = manager_with_mock_models()
    manager.dense_model.embed.side_effect = [
        [np.ones(1)] * EMBEDDING_BATCH_SIZE, RuntimeError("model failed")
    ]
    with pytest.raises(RuntimeError, match="model failed"):
        manager.upsert_chunks(7, 42, [{"text": "1"}] * (EMBEDDING_BATCH_SIZE + 1))
    manager.client.upsert.assert_not_called()
