import os
from pathlib import Path
from threading import Lock
from typing import Protocol

import numpy as np


MODEL_REPO = "minishlab/potion-base-8M"
MODEL_REVISION = "bf8b056651a2c21b8d2565580b8569da283cab23"
MODEL_FILES = ("config.json", "model.safetensors", "tokenizer.json")


class EmbeddingUnavailable(RuntimeError):
    pass


class Embedder(Protocol):
    model_id: str

    def encode(self, texts: list[str]) -> np.ndarray: ...


def model_path() -> Path:
    default = Path(__file__).resolve().parents[2] / "data" / "models" / "potion-base-8M"
    return Path(os.getenv("HIREPILOT_EMBEDDING_MODEL_DIR", str(default))).resolve()


class LocalEmbedder:
    model_id = f"{MODEL_REPO}@{MODEL_REVISION}"

    def __init__(self, directory: Path | None = None):
        self.directory = directory if directory is not None else model_path()
        self._model = None
        self._load_lock = Lock()

    def encode(self, texts: list[str]) -> np.ndarray:
        if self._model is None:
            with self._load_lock:
                if self._model is None:
                    if not all((self.directory / file).is_file() for file in MODEL_FILES):
                        raise EmbeddingUnavailable("The local embedding model is missing. Run the model setup command in README.md.")
                    try:
                        from model2vec import StaticModel

                        self._model = StaticModel.from_pretrained(self.directory, force_download=False, max_length=None)
                    except (OSError, ValueError, RuntimeError, ImportError) as error:
                        raise EmbeddingUnavailable("Could not load the local embedding model. Repeat model setup from README.md.") from error
        return self._model.encode(texts)


def unit_vectors(embedder: Embedder, texts: list[str]) -> np.ndarray:
    vectors = np.asarray(embedder.encode(texts), dtype="<f4")
    if vectors.ndim != 2 or vectors.shape[0] != len(texts) or not vectors.shape[1] or not np.isfinite(vectors).all():
        raise EmbeddingUnavailable("The local embedding model returned invalid vectors.")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)


def download_model() -> None:
    from huggingface_hub import snapshot_download

    directory = model_path()
    snapshot_download(
        repo_id=MODEL_REPO, revision=MODEL_REVISION, local_dir=directory,
        allow_patterns=[*MODEL_FILES, "README.md"], token=False,
    )
    print(f"Local embedding model ready at {directory}")


if __name__ == "__main__":
    download_model()
