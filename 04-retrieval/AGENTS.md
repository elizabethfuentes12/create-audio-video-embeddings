# 04-retrieval

CDK (Python) stack `RetrievalStack`: Cognito-protected API Gateway (`POST /retrieve`) in front of one Lambda that runs vector search on Aurora PostgreSQL (RDS Data API) and optionally answers with Amazon Nova 2 Lite.

## Layout
- `app.py`, `retrieval/retrieval_stack.py`: stack wiring. Reads `/videopgvector/{cluster_arn,secret_arn,video_table_name,bucket_name}` from SSM at synth time (created by stacks 02 and 03).
- `apis/webhooks.py`: REST API, Cognito authorizer on POST, CORS limited to one origin.
- `cognito/`: user pool (no self sign-up) and app client (USER_PASSWORD_AUTH, SRP).
- `lambdas/project_lambdas.py`: Lambda definition, least-privilege `bedrock:InvokeModel`.
- `lambdas/code/retrieval/`: handler (`lambda_function.py`), SQL (`aurora_service.py`), `utils.py`.
- `layers/langchain-core.zip`: prebuilt layer (zip asset, no Docker).
- `tests/unit/`: pytest, no AWS calls.

## Commands
- Test: `pip install -r requirements.txt pytest langchain-core && python -m pytest tests -q`
- Synth/deploy: needs the SSM parameters above in the target Region. `cdk deploy [-c allowed_origin=https://app.example.com]`. Use `AWS_DEFAULT_REGION` (default us-west-2; US Regions only because of the `us.` inference profile). Note that `AWS_REGION`, if set, overrides it for the AWS CLI.

## Conventions
- All SQL values go through Data API `parameters`; `how` and filter keys are allowlisted, `k` is clamped to 1..20. Never build SQL with f-strings from request input.
- Validation errors raise `ValueError` and return a clean 400; any other error returns a generic 500 (no event or exception text).
- `ALLOWED_ORIGIN` (env, set by the stack) is used for the Lambda's CORS header; the API's preflight uses the same origin.
- Clients must send the Cognito **ID token** in `Authorization` (access tokens get 401).
- Status codes: 401 without a valid ID token, 400 validation, 403 for GET or any undefined method (only `POST /retrieve` exists), generic 500. API Gateway cuts requests at 29 s (504) regardless of the Lambda timeout.
- Users are created by an admin (`admin-create-user` + `admin-set-user-password`), see the README. `tests/` holds 32 mocked unit tests.

## State
- Verified on a real deploy: no token/garbage/access token 401, ID token 200, SQL injection payloads in `video_id`, `content_type`, `how`, `k` return empty results or 400 and the table stays intact.
