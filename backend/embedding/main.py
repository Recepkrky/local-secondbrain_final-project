
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeAlias
from uuid import uuid4

import faiss
import numpy as np
import onnxruntime as ort
from huggingface_hub import hf_hub_download
from numpy.typing import NDArray
from tokenizers import Encoding, Tokenizer

from backend.parser.base import Document

MODEL_NAME: str = "BAAI/bge-small-en-v1.5"
MODEL_DIR: Path = Path(__file__).resolve().parents[1] / "models" / "bge-small-en-v1.5"
# Pinned Hugging Face commit; its onnx/model.onnx gives the same vectors as sentence-transformers.
MODEL_REVISION: str = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
MAX_SEQ_LENGTH: int = 512
# Padded tokens per ONNX Runtime call: full-size chunks go one at a time, short texts in groups.
BATCH_TOKENS: int = 512
BATCH_SIZE: int = 32
INDEX_DIR: Path = Path(__file__).resolve().parent / "indexes"
CHUNK_TOKENS: int = 384
CHUNK_OVERLAP: int = 64
VectorArray: TypeAlias = NDArray[np.float32]
QUERY_INSTRUCTION: str = "Represent this sentence for searching relevant passages: "


@dataclass(frozen=True)
class LocatedChunk:
    text: str
    section_index: int
    start_char: int
    end_char: int
    page: int | None = None
    heading: str | None = None


# PyTorch and faiss-cpu each bundle an OpenMP runtime; on macOS a process using both
# crashes (segfault). The model's ONNX export runs on ONNX Runtime instead, without PyTorch.
class OnnxModel:

    def __init__(self) -> None:
        tokenizer_file: str = model_file("tokenizer.json")
        # Token counts and offsets for chunking: no truncation, no padding.
        self.tokenizer: Tokenizer = Tokenizer.from_file(tokenizer_file)
        self.tokenizer.no_truncation()
        self.tokenizer.no_padding()
        # Model input: truncated at 512 tokens like sentence-transformers, padded per batch.
        self._inputs: Tokenizer = Tokenizer.from_file(tokenizer_file)
        self._inputs.enable_truncation(MAX_SEQ_LENGTH)
        self._inputs.no_padding()
        self.max_seq_length: int = MAX_SEQ_LENGTH

        options: ort.SessionOptions = ort.SessionOptions()
        options.log_severity_level = 3
        self.session: ort.InferenceSession = ort.InferenceSession(
            model_file("onnx/model.onnx"), options, providers=["CPUExecutionProvider"],
        )
        self._input_names: set[str] = {item.name for item in self.session.get_inputs()}


    def get_embedding_dimension(self) -> int:
        return int(self.session.get_outputs()[0].shape[-1])


    def encode(self, texts: list[str]) -> VectorArray:
        encodings: list[Encoding] = self._inputs.encode_batch(texts)
        vectors: VectorArray = np.empty((len(texts), self.get_embedding_dimension()), dtype=np.float32)
        for batch in token_batches([len(encoding.ids) for encoding in encodings]):
            width: int = max(len(encodings[i].ids) for i in batch)
            feeds: dict[str, NDArray[np.int64]] = {
                name: np.zeros((len(batch), width), dtype=np.int64)  # 0 is [PAD]
                for name in ("input_ids", "attention_mask", "token_type_ids")
            }
            for row, i in enumerate(batch):
                size: int = len(encodings[i].ids)
                feeds["input_ids"][row, :size] = encodings[i].ids
                feeds["attention_mask"][row, :size] = encodings[i].attention_mask
                feeds["token_type_ids"][row, :size] = encodings[i].type_ids
            hidden: NDArray[np.float32] = self.session.run(
                None, {name: value for name, value in feeds.items() if name in self._input_names},
            )[0]
            # [CLS] pooling, then L2 normalization, as in the model's sentence-transformers config.
            pooled: NDArray[np.float32] = hidden[:, 0]
            vectors[batch] = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
        return vectors


def model_file(name: str) -> str:
    # Missing files are downloaded once from the pinned revision into backend/models.
    path: Path = MODEL_DIR / name
    if not path.is_file():
        hf_hub_download(MODEL_NAME, name, revision=MODEL_REVISION, local_dir=MODEL_DIR)
    return str(path)


def token_batches(lengths: list[int]) -> list[list[int]]:
    # Shortest first, so each batch's padded size (rows x longest row) stays within BATCH_TOKENS.
    batches: list[list[int]] = []
    for i in sorted(range(len(lengths)), key=lambda i: lengths[i]):
        current: list[int] | None = batches[-1] if batches else None
        if current and len(current) < BATCH_SIZE and (len(current) + 1) * lengths[i] <= BATCH_TOKENS:
            current.append(i)
        else:
            batches.append([i])
    return batches


def load_model() -> OnnxModel:
    return OnnxModel()


def chunk_text(
    text: str, model: OnnxModel,
    max_tokens: int = CHUNK_TOKENS, overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    return [text[start:end] for start, end in chunk_spans(text, model, max_tokens, overlap)]


def chunk_spans(
    text: str, model: OnnxModel,
    max_tokens: int = CHUNK_TOKENS, overlap: int = CHUNK_OVERLAP,
) -> list[tuple[int, int]]:
    # Reserve space for BGE special tokens.
    tokenizer: Tokenizer = model.tokenizer
    budget: int = min(max_tokens, model.max_seq_length - tokenizer.num_special_tokens_to_add(False))
    if not 0 <= overlap < budget:
        raise ValueError("Overlap must be smaller than the token budget")
    if not text.strip():
        return []


    offsets: list[tuple[int, int]] = tokenizer.encode(text, add_special_tokens=False).offsets
    chunks: list[tuple[int, int]] = []
    start: int = 0

    while start < len(offsets):
        end: int = min(start + budget, len(offsets))
        # Recheck tokens at word boundaries.
        while True:
            chunk: str = text[offsets[start][0]:offsets[end - 1][1]]
            if len(tokenizer.encode(chunk, add_special_tokens=False)) <= budget:
                break
            end -= 1
            if end <= start:
                raise ValueError("A token cannot fit into the chunk budget")

        chunks.append((offsets[start][0], offsets[end - 1][1]))
        if end == len(offsets):
            break

        start = max(start + 1, end - overlap)
    return chunks


def chunk_document(document: Document, model: OnnxModel) -> list[LocatedChunk]:
    chunks: list[LocatedChunk] = []
    for section_index, section in enumerate(document.sections):
        for start, end in chunk_spans(section.text, model):
            chunks.append(LocatedChunk(section.text[start:end], section_index, start, end,
                                       page=section.page, heading=section.heading))
    return chunks


class EmbeddingStore:

    def __init__(
        self, index_dir: Path = INDEX_DIR, model: OnnxModel | None = None,
    ) -> None:
        self.index_dir: Path = index_dir
        self._model: OnnxModel | None = model

        self.chunk_index: Any = None
        self.file_index: Any = None
        self.records: dict[str, dict[str, Any]] = {}
        self._loaded: bool = False


    @property
    def model(self) -> OnnxModel:
        if self._model is None:
            self._model = load_model()
        return self._model


    def load_indexes(self) -> None:
        if self._loaded:
            return

        dimension: int = int(self.model.get_embedding_dimension())
        pointer: Path = self.index_dir / "current.json"

        if pointer.exists():
            manifest: dict[str, Any] = json.loads(pointer.read_text())
            if manifest["model"] != MODEL_NAME or manifest["chunking"] != [CHUNK_TOKENS, CHUNK_OVERLAP]:
                raise ValueError("Saved indexes use a different model/chunking configuration")

            snapshot: Path = self.index_dir / manifest["generation"]
            self.chunk_index = faiss.read_index(str(snapshot / "chunks.faiss"))
            self.file_index = faiss.read_index(str(snapshot / "files.faiss"))
            self.records = manifest["records"]
            if self.chunk_index.d != dimension or self.file_index.d != dimension:
                raise ValueError("Saved index dimensions do not match BGE")

        else:
            self.chunk_index = faiss.IndexIDMap2(faiss.IndexFlatIP(dimension))
            self.file_index = faiss.IndexIDMap2(faiss.IndexFlatIP(dimension))
            self.records = {}

        self._loaded = True


    def reload(self) -> None:
        self._loaded = False
        self.load_indexes()


    def embed(self, chunks: list[str]) -> tuple[VectorArray, VectorArray | None]:
        self.load_indexes()
        if not chunks:
            return np.empty((0, self.chunk_index.d), dtype=np.float32), None

        vectors: VectorArray = np.ascontiguousarray(self.model.encode(chunks), dtype=np.float32)


        # Normalize the mean chunk vector.
        file_vector: VectorArray = np.ascontiguousarray(vectors.mean(axis=0, keepdims=True))
        norm: float = float(np.linalg.norm(file_vector))
        if not np.isfinite(vectors).all() or not np.isfinite(norm) or norm == 0:
            raise ValueError("BGE produced invalid or zero embeddings")

        file_vector /= norm
        return vectors, file_vector


    def contains(self, file_id: int, digest: str) -> bool:
        self.load_indexes()
        return self.records.get(str(file_id), {}).get("hash") == digest


    def embed_query(self, query: str) -> VectorArray:
        self.load_indexes()
        if not query.strip():
            raise ValueError("Search query cannot be empty")
        vector: VectorArray = np.ascontiguousarray(
            self.model.encode([QUERY_INSTRUCTION + query.strip()]), dtype=np.float32,
        )
        if vector.shape != (1, self.chunk_index.d) or not np.isfinite(vector).all() or np.linalg.norm(vector) == 0:
            raise ValueError("BGE produced an invalid query vector")
        return vector


    def remove(self, file_id: int) -> None:
        self.load_indexes()
        record: dict[str, Any] = self.records.pop(str(file_id), {})
        chunk_ids: list[int] = record.get("chunk_ids", [])

        if chunk_ids:
            self.chunk_index.remove_ids(np.asarray(chunk_ids, dtype=np.int64))
        self.file_index.remove_ids(np.asarray([file_id], dtype=np.int64))


    def replace(
        self, file_id: int, digest: str, chunk_ids: list[int],
        vectors: VectorArray, file_vector: VectorArray | None,
    ) -> None:
        self.remove(file_id)

        if chunk_ids:
            self.chunk_index.add_with_ids(vectors, np.asarray(chunk_ids, dtype=np.int64))
        if file_vector is not None:
            self.file_index.add_with_ids(file_vector, np.asarray([file_id], dtype=np.int64))
        self.records[str(file_id)] = {"hash": digest, "chunk_ids": chunk_ids}


    def persist(self) -> None:
        # Publish both indexes as one snapshot.
        self.load_indexes()
        self.index_dir.mkdir(parents=True, exist_ok=True)
        generation: str = uuid4().hex
        snapshot: Path = self.index_dir / generation
        snapshot.mkdir()
        temporary: Path = self.index_dir / f"{generation}.json.tmp"


        try:
            for name, index in (("chunks", self.chunk_index), ("files", self.file_index)):
                path: Path = snapshot / f"{name}.faiss"
                faiss.write_index(index, str(path))
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())

            self._sync_directory(snapshot)

            manifest: dict[str, Any] = {
                "generation": generation, "model": MODEL_NAME,
                "chunking": [CHUNK_TOKENS, CHUNK_OVERLAP], "records": self.records,
            }
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(manifest, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.index_dir / "current.json")

        except Exception:
            temporary.unlink(missing_ok=True)
            shutil.rmtree(snapshot, ignore_errors=True)
            self.reload()
            raise


        self._sync_directory(self.index_dir)
        for old in self.index_dir.iterdir():
            if old.is_dir() and old.name != generation and len(old.name) == 32:
                shutil.rmtree(old, ignore_errors=True)


    @staticmethod
    def _sync_directory(path: Path) -> None:
        descriptor: int = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
