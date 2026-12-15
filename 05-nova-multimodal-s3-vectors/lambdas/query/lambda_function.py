import json
import os

import boto3

bedrock = boto3.client("bedrock-runtime")
s3vectors = boto3.client("s3vectors")

INDEX_ARN = os.environ["INDEX_ARN"]
EMBED_MODEL_ID = os.environ["EMBED_MODEL_ID"]
ANSWER_MODEL_ID = os.environ["ANSWER_MODEL_ID"]
DIMENSION = int(os.environ["DIMENSION"])

SYSTEM_PROMPT = (
    "You answer questions about videos using only the segments inside <segments>. "
    "Each segment has its video, its time range and what is said in it. "
    "Cite the video and time range for every fact, like (video/talk.mp4 01:15-01:30). "
    "If the segments do not contain the answer, say you could not find it in the videos."
)


def response(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body)}


def embed_query(text):
    body = {
        "schemaVersion": "nova-multimodal-embed-v1",
        "taskType": "SINGLE_EMBEDDING",
        "singleEmbeddingParams": {
            "embeddingPurpose": "GENERIC_RETRIEVAL",
            "embeddingDimension": DIMENSION,
            "text": {"truncationMode": "END", "value": text},
        },
    }
    result = bedrock.invoke_model(modelId=EMBED_MODEL_ID, body=json.dumps(body))
    return json.loads(result["body"].read())["embeddings"][0]["embedding"]


def mmss(seconds):
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def parse(event):
    try:
        body = json.loads(event.get("body") or "{}")
    except json.JSONDecodeError:
        raise ValueError("body must be JSON")
    question = body.get("question")
    if not isinstance(question, str) or not 0 < len(question.strip()) <= 1000:
        raise ValueError("question must be a string of 1 to 1000 characters")
    video = body.get("video")
    if video is not None and not isinstance(video, str):
        raise ValueError("video must be a string such as video/my-video.mp4")
    top_k = body.get("top_k", 5)
    if type(top_k) is not int or not 1 <= top_k <= 10:
        raise ValueError("top_k must be an integer from 1 to 10")
    return question.strip(), video, top_k


def lambda_handler(event, context):
    try:
        question, video, top_k = parse(event)
    except ValueError as error:
        return response(400, {"error": str(error)})

    query = {"indexArn": INDEX_ARN, "topK": top_k, "queryVector": {"float32": embed_query(question)}, "returnMetadata": True, "returnDistance": True}
    if video:
        query["filter"] = {"source": {"$eq": video}}
    matches = s3vectors.query_vectors(**query)["vectors"]

    # The video and transcript vectors of one segment often both match; keep the closest one.
    segments = {}
    for match in matches:
        meta = match["metadata"]
        segments.setdefault((meta["source"], meta["start_s"]), {**meta, "distance": match["distance"]})
    sources = list(segments.values())
    if not sources:
        return response(200, {"answer": "No video segments are indexed yet.", "sources": []})

    context_text = "\n".join(
        f"<segment video=\"{s['source']}\" time=\"{mmss(s['start_s'])}-{mmss(s['end_s'])}\">{s.get('transcript') or '(no speech)'}</segment>"
        for s in sources
    )
    result = bedrock.converse(
        modelId=ANSWER_MODEL_ID,
        system=[{"text": SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": f"<segments>\n{context_text}\n</segments>\n\nQuestion: {question}"}]}],
        inferenceConfig={"maxTokens": 800, "temperature": 0.2},
    )
    answer = next(c["text"] for c in result["output"]["message"]["content"] if "text" in c)
    for s in sources:
        s.pop("transcript", None)
    return response(200, {"answer": answer, "sources": sources})
