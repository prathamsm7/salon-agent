from typing import Any, Optional

from upstash_vector import Index
import os

VECTOR_INDEX_NAME = os.environ.get("UPSTASH_VECTOR_INDEX_NAME", "policies")


class PolicyVector:
    def __init__(self) -> None:
        url = os.environ.get("UPSTASH_VECTOR_REST_URL")
        token = os.environ.get("UPSTASH_VECTOR_REST_TOKEN")
        if not url or not token:
            raise RuntimeError("Vector DB credentials are not configured.")
        self.index = Index(url=url, token=token)

    def query_policy(self, query_text: str) -> Optional[Any]:
        results = self.index.query(data=query_text, top_k=1, include_metadata=True)
        if results and results[0].metadata:
            return results[0].metadata
        return None
