CREATE INDEX dataset_documents_embedding_hnsw
    ON dataset_documents USING hnsw (embedding vector_cosine_ops);
