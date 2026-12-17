import importlib.util
import io
import json
import os
import sys
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.update(INDEX_ARN="arn:aws:s3vectors:us-east-1:<account-id>:bucket/b/index/i", EMBED_MODEL_ID="embed", ANSWER_MODEL_ID="answer", DIMENSION="4")

import stack  # noqa: E402

stack.LAYER_DIR.joinpath("python").mkdir(parents=True, exist_ok=True)  # normally filled by the cdk.json "build" step


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "lambdas" / name / "lambda_function.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def template():
    app = cdk.App()
    return Template.from_stack(stack.NovaVideoSearchStack(app, "Test", env=cdk.Environment(region="us-east-1")))


def statements(template):
    for policy in template.find_resources("AWS::IAM::Policy").values():
        yield from policy["Properties"]["PolicyDocument"]["Statement"]


def test_no_wildcard_actions(template):
    for statement in statements(template):
        actions = statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        assert all("*" not in a for a in actions), statement


def test_only_start_transcription_job_uses_resource_star_and_is_scoped_to_the_bucket(template):
    star = [s for s in statements(template) if s["Resource"] == "*"]
    assert [s["Action"] for s in star] == ["transcribe:StartTranscriptionJob"]
    assert "transcribe:OutputBucketName" in star[0]["Condition"]["StringEquals"]


def test_state_machine_can_start_async_invoke_on_the_model_and_the_async_resource(template):
    # StartAsyncInvoke needs bedrock:InvokeModel on the model AND on async-invoke/*.
    # Without the second resource the ingest run fails with AccessDenied (found in a live deploy).
    invoke = [s for s in statements(template) if "bedrock:InvokeModel" in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
              and any("async-invoke" in json.dumps(r) for r in (s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]))]
    assert len(invoke) == 1, invoke
    resources = json.dumps(invoke[0]["Resource"])
    assert "foundation-model" in resources and "async-invoke/*" in resources


def test_answer_model_is_called_through_an_inference_profile(template):
    # Nova 2 Lite rejects on-demand invocation with the bare model id (found in a live deploy).
    assert stack.ANSWER_MODEL_ID.startswith("us."), stack.ANSWER_MODEL_ID
    gated = [s for s in statements(template) if "Condition" in s and "bedrock:InferenceProfileArn" in json.dumps(s["Condition"])]
    assert len(gated) == 1, gated
    assert "inference-profile/" + stack.ANSWER_MODEL_ID in json.dumps(gated[0]["Condition"])
    assert all("foundation-model/amazon.nova-2-lite-v1:0" in json.dumps(r) for r in gated[0]["Resource"])


def test_media_bucket_is_private_and_tls_only(template):
    template.has_resource_properties("AWS::S3::Bucket", {
        "PublicAccessBlockConfiguration": {"BlockPublicAcls": True, "BlockPublicPolicy": True, "IgnorePublicAcls": True, "RestrictPublicBuckets": True},
    })
    template.has_resource_properties("AWS::S3::BucketPolicy", {"PolicyDocument": {"Statement": Match.array_with([Match.object_like({
        "Effect": "Deny", "Condition": {"Bool": {"aws:SecureTransport": "false"}},
    })])}})


def test_vector_index_matches_nova_embeddings(template):
    template.has_resource_properties("AWS::S3Vectors::Index", {
        "DataType": "float32", "Dimension": 1024, "DistanceMetric": "cosine",
        "MetadataConfiguration": {"NonFilterableMetadataKeys": ["transcript"]},
    })
    for resource in [*template.find_resources("AWS::S3Vectors::Index").values(), *template.find_resources("AWS::S3Vectors::VectorBucket").values()]:
        assert resource["DeletionPolicy"] == "Delete"


def test_lambdas_are_arm64_python313(template):
    functions = template.find_resources("AWS::Lambda::Function", {"Properties": {"Handler": "lambda_function.lambda_handler"}})
    assert len(functions) == 2
    for function in functions.values():
        assert function["Properties"]["Architectures"] == ["arm64"]
        assert function["Properties"]["Runtime"] == "python3.13"


def test_api_requires_cognito(template):
    methods = template.find_resources("AWS::ApiGateway::Method")
    assert [m["Properties"]["HttpMethod"] for m in methods.values()] == ["POST"]
    template.has_resource_properties("AWS::ApiGateway::Method", {"AuthorizationType": "COGNITO_USER_POOLS"})


def test_state_machine_definition_is_a_closed_graph():
    definition = stack.ingest_definition()

    def check(states, start):
        assert start in states
        for name, state in states.items():
            for target in [state.get("Next"), state.get("Default"), *[c["Next"] for c in state.get("Choices", []) + state.get("Catch", [])]]:
                assert target is None or target in states, (name, target)
            for branch in state.get("Branches", []):
                check(branch["States"], branch["StartAt"])

    check(definition["States"], definition["StartAt"])
    params = definition["States"]["EmbedAndTranscribe"]["Branches"][0]["States"]["StartEmbedding"]["Arguments"]["ModelInput"]
    assert params["taskType"] == "SEGMENTED_EMBEDDING"
    assert params["segmentedEmbeddingParams"]["video"]["embeddingMode"] == "AUDIO_VIDEO_COMBINED"
    branches = definition["States"]["EmbedAndTranscribe"]["Branches"]
    assert branches[0]["States"]["StartEmbedding"]["Retry"][0]["ErrorEquals"] == ["BedrockRuntime.ThrottlingException", "BedrockRuntime.ServiceQuotaExceededException"]
    start_transcription = branches[1]["States"]["StartTranscription"]
    assert start_transcription["Retry"][0]["ErrorEquals"] == ["Transcribe.LimitExceededException"]
    assert start_transcription["Catch"][0]["Output"] == {"status": "FAILED"}


class FakeS3:
    def __init__(self, objects):
        self.objects = objects

    def get_paginator(self, _):
        return self

    def paginate(self, Bucket, Prefix):
        return [{"Contents": [{"Key": k} for k in self.objects if k.startswith(Prefix)]}]

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key].encode())}


class FakeBedrock:
    def invoke_model(self, modelId, body):
        return {"body": io.BytesIO(json.dumps({"embeddings": [{"embedding": [0.1, 0.2, 0.3, 0.4]}]}).encode())}

    def converse(self, **kwargs):
        self.prompt = kwargs["messages"][0]["content"][0]["text"]
        return {"output": {"message": {"content": [{"text": "It starts at 00:00 (video/a.mp4 00:00-00:15)."}]}}}


class FakeVectors:
    def __init__(self, matches=()):
        self.put, self.matches, self.query = [], list(matches), None

    def put_vectors(self, indexArn, vectors):
        self.put.extend(vectors)

    def query_vectors(self, **kwargs):
        self.query = kwargs
        return {"vectors": self.matches}


def test_write_vectors_aligns_transcript_with_segments():
    module = load("write_vectors")
    segments = [
        {"embedding": [1, 0, 0, 0], "segmentMetadata": {"segmentIndex": 0, "segmentStartSeconds": 0, "segmentEndSeconds": 15}, "status": "SUCCESS"},
        {"embedding": [0, 1, 0, 0], "segmentMetadata": {"segmentIndex": 1, "segmentStartSeconds": 15, "segmentEndSeconds": 20}, "status": "SUCCESS"},
    ]
    transcript = {"results": {"items": [
        {"type": "pronunciation", "start_time": "1.0", "alternatives": [{"content": "Hello"}]},
        {"type": "punctuation", "alternatives": [{"content": ","}]},
        {"type": "pronunciation", "start_time": "2.0", "alternatives": [{"content": "world"}]},
    ]}}
    module.s3 = FakeS3({
        "embeddings/run/job/segmented-embedding-result.json": json.dumps({"embeddingResults": [
            {"embeddingType": "AUDIO_VIDEO_COMBINED", "status": "SUCCESS", "outputFileUri": "s3://bkt/embeddings/run/job/embedding-audio-video.jsonl"},
        ]}),
        "embeddings/run/job/embedding-audio-video.jsonl": "\n".join(json.dumps(s) for s in segments),
        "transcripts/run.json": json.dumps(transcript),
    })
    module.bedrock, module.s3vectors = FakeBedrock(), FakeVectors()

    result = module.lambda_handler({"bucket": "bkt", "key": "video/a.mp4", "embeddings_prefix": "embeddings/run/", "transcript_key": "transcripts/run.json", "transcript_ok": True}, None)

    assert result == {"source": "video/a.mp4", "vectors": 3, "transcript": True}
    keys = {v["key"]: v["metadata"] for v in module.s3vectors.put}
    assert keys["video/a.mp4#video#0"]["transcript"] == "Hello, world"
    assert keys["video/a.mp4#transcript#0"]["content_type"] == "transcript"
    assert keys["video/a.mp4#video#1"]["transcript"] == ""
    assert "video/a.mp4#transcript#1" not in keys


@pytest.mark.parametrize("body", ["not json", "{}", '{"question": ""}', '{"question": "q", "top_k": 50}', '{"question": "q", "top_k": true}', '{"question": "q", "video": 3}'])
def test_query_rejects_bad_input(body):
    assert load("query").lambda_handler({"body": body}, None)["statusCode"] == 400


def test_query_filters_dedupes_and_cites():
    module = load("query")
    meta = {"source": "video/a.mp4", "start_s": 0, "end_s": 15, "transcript": "Hello, world"}
    module.bedrock = FakeBedrock()
    module.s3vectors = FakeVectors([
        {"key": "video/a.mp4#transcript#0", "distance": 0.1, "metadata": {**meta, "content_type": "transcript"}},
        {"key": "video/a.mp4#video#0", "distance": 0.2, "metadata": {**meta, "content_type": "video"}},
    ])

    result = module.lambda_handler({"body": json.dumps({"question": "How does it start?", "video": "video/a.mp4"})}, None)

    body = json.loads(result["body"])
    assert result["statusCode"] == 200
    assert module.s3vectors.query["filter"] == {"source": {"$eq": "video/a.mp4"}}
    assert body["sources"] == [{"source": "video/a.mp4", "start_s": 0, "end_s": 15, "content_type": "transcript", "distance": 0.1}]
    assert 'time="00:00-00:15">Hello, world<' in module.bedrock.prompt


def test_write_vectors_without_transcript_stores_video_only():
    module = load("write_vectors")
    segment = {"embedding": [1, 0, 0, 0], "segmentMetadata": {"segmentIndex": 0, "segmentStartSeconds": 0, "segmentEndSeconds": 15}, "status": "SUCCESS"}
    module.s3 = FakeS3({
        "embeddings/run/job/segmented-embedding-result.json": json.dumps({"embeddingResults": [
            {"embeddingType": "AUDIO_VIDEO_COMBINED", "status": "SUCCESS", "outputFileUri": "s3://bkt/embeddings/run/job/embedding-audio-video.jsonl"},
        ]}),
        "embeddings/run/job/embedding-audio-video.jsonl": json.dumps(segment),
    })
    module.bedrock, module.s3vectors = FakeBedrock(), FakeVectors()

    result = module.lambda_handler({"bucket": "bkt", "key": "video/a.mp4", "embeddings_prefix": "embeddings/run/", "transcript_key": "transcripts/run.json", "transcript_ok": False}, None)

    assert result == {"source": "video/a.mp4", "vectors": 1, "transcript": False}
    assert [v["metadata"]["content_type"] for v in module.s3vectors.put] == ["video"]
