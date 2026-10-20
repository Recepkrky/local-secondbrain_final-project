# Run from the project root: python -m backend.script

import faiss
import numpy as np

from backend.embedding.main import QUERY_INSTRUCTION, load_model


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
    vectors = np.ascontiguousarray(model.encode(texts), dtype=np.float32)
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

    query_vector = np.ascontiguousarray(
        model.encode([QUERY_INSTRUCTION + question]),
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