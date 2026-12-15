import json
import os
from multimodal_retriever import CustomMultimodalRetriever
from aurora_service import AuroraPostgres
from utils import build_response
from parse_retrieved_docs import parse_docs_for_context, text_content_block
from bedrock_llm import ThinkingLLM

# Get Data from environment variables, never share secrets!
cluster_arn = os.environ.get("CLUSTER_ARN")
credentials_arn = os.environ.get("SECRET_ARN")
database_name = os.environ.get("DATABASE_NAME")
model_id = os.environ.get("MODEL_ID")

# Initialize Aurora PostgreSQL client
aurora = AuroraPostgres(cluster_arn, database_name, credentials_arn)

# Verify Aurora Cluster conectivity:
aurora.execute_statement("select count(*) from bedrock_integration.knowledge_bases")


MAX_QUERY_LENGTH = 1000


def retrieve(event):
    # Extract information from the event
    video_id = event.get("video_id")
    content_type = event.get("content_type")
    query = event.get("query", "hola")
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_LENGTH:
        raise ValueError(f"query must be a non-empty string of at most {MAX_QUERY_LENGTH} characters")
    how = event.get("how", "cosine")
    k = event.get("k", 5)
    if isinstance(k, bool) or not isinstance(k, (int, str)):
        raise ValueError("k must be an integer")
    try:
        k = int(k)
    except ValueError:
        raise ValueError("k must be an integer")
    if how not in ("cosine", "l2"):
        raise ValueError("how must be one of ['cosine', 'l2']")

    filter = []
    if video_id: filter.append(dict(key="source", value=str(video_id)))
    if content_type: filter.append(dict(key="content_type", value=str(content_type)))

    retriever = CustomMultimodalRetriever(aurora_cluster=aurora, how=how, k=k)
    docs  = retriever.invoke(input=query, filter=filter)
    return docs


def retrieve_generate(event):
    query = event.get("query", "hola")
    docs  = retrieve(event)
    parsed_docs = parse_docs_for_context(docs)
    llm = ThinkingLLM(model_id=model_id)

    user_message = f"""Answer the user's questions based on the below context. 
If the context doesn't contain any relevant information to the question, don't make something up and just say "I don't know". 
For each statement in your response provide a [document_number] where n is the document number that provides the response. Dont include the actual content, just the [document_number].

<question>
{query}
</question>

<documents>
"""
    llm_response = llm.answer([text_content_block(user_message), *parsed_docs, text_content_block("</documents>")])

    answer = next((block["text"] for block in llm_response if "text" in block), "")
    return {"docs":docs, "response":answer}


def process_event(api_event):
    # Extract information from the event
    body = api_event.get("body", "{}")
    if not body:
        body = "{}"
    try:
        body = json.loads(body)
    except (TypeError, ValueError):
        raise ValueError("Request body must be valid JSON")
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")
    return body


def lambda_handler(api_event, context):

    try:
        # Process the API Gateway event to extract the body
        event = process_event(api_event)
        print("Processed event body:", json.dumps(event))

        method = event.get("method", "retrieve")

        if method == "retrieve":
            docs = retrieve(event)
            docs_json = json.dumps({"docs": [json.loads(doc.model_dump_json()) for doc in docs] })
            
            # Return the response
            response = build_response(200, docs_json)
            print (response)
            return response
        
        elif method == "retrieve_generate":

            response_and_docs = retrieve_generate(event)
            llm_response = response_and_docs.get("response")
            docs = response_and_docs.get("docs")
            docs_json = json.dumps({"docs": [json.loads(doc.model_dump_json()) for doc in docs] })
            response_json = json.dumps({"response": llm_response, "docs": docs_json})

            # Return the response
            response = build_response(200, response_json)
            print (response)
            return response
        else:
            return build_response(400, json.dumps({"message": "Invalid method"}))

    except ValueError as e:
        return build_response(400, json.dumps({"message": str(e)}))

    except Exception as e:
        print(f"Error processing results: {str(e)}")
        return build_response(500, json.dumps({"message": "Internal server error"}))


