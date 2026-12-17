import json
import os

import boto3

s3 = boto3.client("s3")
bedrock = boto3.client("bedrock-runtime")
s3vectors = boto3.client("s3vectors")

INDEX_ARN = os.environ["INDEX_ARN"]
EMBED_MODEL_ID = os.environ["EMBED_MODEL_ID"]
DIMENSION = int(os.environ["DIMENSION"])
BATCH = 100


def read_json(bucket, key):
    return json.loads(s3.get_object(Bucket=bucket, Key=key)["Body"].read())


def split_uri(uri):
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    return bucket, key


def embed_text(text):
    body = {
        "schemaVersion": "nova-multimodal-embed-v1",
        "taskType": "SINGLE_EMBEDDING",
        "singleEmbeddingParams": {
            "embeddingPurpose": "GENERIC_INDEX",
            "embeddingDimension": DIMENSION,
            "text": {"truncationMode": "END", "value": text},
        },
    }
    response = bedrock.invoke_model(modelId=EMBED_MODEL_ID, body=json.dumps(body))
    return json.loads(response["body"].read())["embeddings"][0]["embedding"]


def video_segments(bucket, prefix):
    """Yield (embedding, start_s, end_s) from the Nova async output under prefix."""
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
    result_key = next(o["Key"] for p in pages for o in p.get("Contents", []) if o["Key"].endswith("segmented-embedding-result.json"))
    for result in read_json(bucket, result_key)["embeddingResults"]:
        if result["status"] == "FAILURE":
            print(f"Skipping {result['embeddingType']}: {result.get('failureReason')} {result.get('message')}")
            continue
        body = s3.get_object(Bucket=bucket, Key=split_uri(result["outputFileUri"])[1])["Body"].read()
        for line in body.decode().splitlines():
            segment = json.loads(line)
            if segment["status"] == "SUCCESS":
                meta = segment["segmentMetadata"]
                yield segment["embedding"], meta["segmentStartSeconds"], meta["segmentEndSeconds"]


def transcript_words(transcript):
    """Return [(start_s, word)] from an Amazon Transcribe result, punctuation glued to the previous word."""
    words = []
    for item in transcript["results"]["items"]:
        content = item["alternatives"][0]["content"]
        if item["type"] == "punctuation" and words:
            words[-1] = (words[-1][0], words[-1][1] + content)
        elif item["type"] == "pronunciation":
            words.append((float(item["start_time"]), content))
    return words


def lambda_handler(event, context):
    bucket, source = event["bucket"], event["key"]
    # A video with no speech can fail transcription; its video segments are still indexed.
    words = transcript_words(read_json(bucket, event["transcript_key"])) if event["transcript_ok"] else []

    vectors = []
    for i, (embedding, start, end) in enumerate(video_segments(bucket, event["embeddings_prefix"])):
        text = " ".join(w for t, w in words if start <= t < end)
        metadata = {"source": source, "start_s": start, "end_s": end, "transcript": text}
        vectors.append({"key": f"{source}#video#{i}", "data": {"float32": embedding}, "metadata": {**metadata, "content_type": "video"}})
        if text:
            vectors.append({"key": f"{source}#transcript#{i}", "data": {"float32": embed_text(text)}, "metadata": {**metadata, "content_type": "transcript"}})

    for i in range(0, len(vectors), BATCH):
        s3vectors.put_vectors(indexArn=INDEX_ARN, vectors=vectors[i:i + BATCH])
    print(f"Stored {len(vectors)} vectors for {source} (transcript: {event['transcript_ok']})")
    return {"source": source, "vectors": len(vectors), "transcript": event["transcript_ok"]}
