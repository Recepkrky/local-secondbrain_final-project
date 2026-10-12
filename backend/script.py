from pathlib import Path

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer


MODEL_NAME = "BAAI/bge-small-en-v1.5"
BASE_DIR = Path(__file__).resolve().parent
MODEL_DIR = BASE_DIR / "models" / "bge-small-en-v1.5"

QUERY_INSTRUCTION = (
    "Represent this sentence for searching relevant passages: "
)


def load_model():
    if MODEL_DIR.is_dir():
        print(f"Loading local model: {MODEL_DIR}")

        return SentenceTransformer(
            str(MODEL_DIR),
            device="cpu",
            local_files_only=True
        )

    print(f"Downloading model: {MODEL_NAME}")

    model = SentenceTransformer(
        MODEL_NAME,
        device="cpu"
    )

    MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
    model.save(str(MODEL_DIR))

    print(f"Model saved to: {MODEL_DIR}")
    return model


def main():
    model = load_model()

    texts = [
        "Docker containers package applications and their dependencies.",
        "PostgreSQL is a relational database management system.",
        "Plants need water and sunlight to grow.",
        "Kubernetes is a container orchestration platform.",
        "Terraform is an infrastructure as code tool.",
        "AWS provides EKS, a managed Kubernetes service."
    ]

    # Embed passages without the query instruction.
    vectors = model.encode(
        texts,
        batch_size=32,
        normalize_embeddings=True,
        convert_to_numpy=True
    )

    vectors = np.ascontiguousarray(vectors, dtype=np.float32)
    print("Vector shape:", vectors.shape)  # (6, 384)

    # Create a NEW index for BGE embeddings.
    dimension = vectors.shape[1]
    index = faiss.IndexIDMap2(faiss.IndexFlatIP(dimension))

    # In the real application, these IDs come from SQLite.
    chunk_ids = np.arange(
        101,
        101 + len(texts),
        dtype=np.int64
    )

    index.add_with_ids(vectors, chunk_ids)
    print("Indexed vectors:", index.ntotal)

    # Embed the query with BGE's search instruction.
    question = "How do I package an application with its dependencies?"

    query_vector = model.encode(
        [QUERY_INSTRUCTION + question],
        normalize_embeddings=True,
        convert_to_numpy=True
    )

    query_vector = np.ascontiguousarray(
        query_vector,
        dtype=np.float32
    )

    scores, ids = index.search(query_vector, k=3)

    # Temporary mapping for this demo only.
    text_by_id = dict(zip(chunk_ids.tolist(), texts))

    for chunk_id, score in zip(ids[0], scores[0]):
        if chunk_id == -1:
            continue

        print()
        print("Chunk ID:", int(chunk_id))
        print("Similarity:", float(score))
        print("Text:", text_by_id[int(chunk_id)])


if __name__ == "__main__":
    main()