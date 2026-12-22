import threading

import boto3
from botocore.validate import validate_parameters

from lgagent.bedrock_knowledge import BedrockTarget

_AGENT = boto3.client("bedrock-agent", region_name="us-west-2").meta.service_model
_RUNTIME = boto3.client("bedrock-agent-runtime", region_name="us-west-2").meta.service_model


class FakeBedrock:
    """Stands for both Bedrock clients: the documents of one managed knowledge base, and the filter `BedrockKnowledge` sends."""

    def __init__(self):
        self.documents: dict[str, tuple[str, dict]] = {}  # id -> (text, attributes)
        self.ingested: list[str] = []
        self.contents: list[dict] = []
        self.status = "INDEXED"
        self.refuse_delete = False
        self.fail_search = False
        self.search_gate: threading.Event | None = None  # set to hold a search in the middle
        self.searching = False

    def target(self, source: str = "DS00000000") -> BedrockTarget:
        return BedrockTarget("KB00000000", source, self, self)

    def ingest_knowledge_base_documents(self, **params):
        validate_parameters(params, _AGENT.operation_model("IngestKnowledgeBaseDocuments").input_shape)
        for document in params["documents"]:
            custom = document["content"]["custom"]
            inline = custom["inlineContent"]
            data = inline["byteContent"]["data"]
            assert len(data) <= _AGENT.shape_for("ByteContentDoc").members["data"].metadata["max"]  # botocore does not check this itself
            text = data.decode("utf-8", "replace")
            attributes = {a["key"]: a["value"]["stringValue"] for a in document["metadata"]["inlineAttributes"]}
            doc_id = custom["customDocumentIdentifier"]["id"]
            self.documents[doc_id] = (text, attributes)
            self.contents.append(inline)
            self.ingested.append(doc_id)
        return {}

    def get_knowledge_base_documents(self, **params):
        validate_parameters(params, _AGENT.operation_model("GetKnowledgeBaseDocuments").input_shape)
        return {
            "documentDetails": [
                {"identifier": i, "status": self.status if i["custom"]["id"] in self.documents else "NOT_FOUND"} for i in params["documentIdentifiers"]
            ]
        }

    def delete_knowledge_base_documents(self, **params):
        validate_parameters(params, _AGENT.operation_model("DeleteKnowledgeBaseDocuments").input_shape)
        if not self.refuse_delete:
            for identifier in params["documentIdentifiers"]:
                self.documents.pop(identifier["custom"]["id"], None)
        status = "IGNORED" if self.refuse_delete else "DELETING"
        return {"documentDetails": [{"identifier": i, "status": status} for i in params["documentIdentifiers"]]}

    def retrieve(self, **params):
        validate_parameters(params, _RUNTIME.operation_model("Retrieve").input_shape)
        if self.fail_search:
            raise RuntimeError("the endpoint and the key")
        if self.search_gate:
            self.searching = True
            self.search_gate.wait(5)
        search = params["retrievalConfiguration"]["managedSearchConfiguration"]
        user, versions = search["filter"]["andAll"]
        hits = [
            {"content": {"text": text}, "metadata": attributes}
            for text, attributes in self.documents.values()
            if attributes["user_id"] == user["equals"]["value"] and attributes["version"] in versions["in"]["value"]
        ]
        return {"retrievalResults": hits[: search["numberOfResults"]]}
