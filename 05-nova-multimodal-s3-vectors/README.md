# Ask Your Video v2: Amazon Nova Multimodal Embeddings + Amazon S3 Vectors

Ask questions about your videos and get answers with timestamps. This is the serverless version of the pipeline in folders `01` to `04`: no container, no Docker, no VPC and no database to keep running. One CDK app deploys everything.

- [Amazon Nova Multimodal Embeddings](https://docs.aws.amazon.com/nova/latest/userguide/nova-embeddings.html) splits the video into 15-second segments and embeds the picture and the sound of each segment together (`SEGMENTED_EMBEDDING`, `AUDIO_VIDEO_COMBINED`). It replaces the ECS task, FFmpeg and the Titan frame embeddings.
- [Amazon S3 Vectors](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors.html) stores the vectors. It replaces Aurora pgvector, so you pay per request and per GB stored and nothing while it sits idle.
- [Amazon Transcribe](https://aws.amazon.com/transcribe/) writes the transcript. Each segment keeps the words spoken in it, and those words get their own text vector in the same index.
- [Amazon Nova 2 Lite](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-2-lite.html) answers the question from the closest segments and cites the video and time range.

All of these are generally available. The stack deploys to **us-east-1** because Nova Multimodal Embeddings is available only there.

## How does it work?

```
upload video/*.mp4 ─► S3 ─► EventBridge ─► Step Functions
                                             ├─ Bedrock StartAsyncInvoke (Nova Multimodal Embeddings, segmented)
                                             ├─ Transcribe StartTranscriptionJob
                                             └─► Lambda write_vectors ─► S3 Vectors index "video-segments"

POST /ask (Cognito ID token) ─► API Gateway ─► Lambda query ─► embed question ─► S3 Vectors QueryVectors ─► Nova 2 Lite
```

Step Functions calls Bedrock and Transcribe directly through AWS SDK integrations and polls both jobs every 30 seconds. The `write_vectors` Lambda matches each 15-second segment with the transcript words spoken in it and stores two vectors per segment (`content_type` = `video` and `transcript`) with the metadata `source`, `start_s`, `end_s` and `transcript`. A video with no speech is still indexed, with video vectors only.

## What do I need?

- An AWS account and the AWS CLI v2 with credentials for it (`AWS_PROFILE=<your-profile>` or environment variables)
- Python 3.12 or later and Node.js 22 (for `npx aws-cdk`)
- No Docker. You don't need to request model access: Bedrock serverless models are enabled by default.

## How do I deploy it?

```bash
git clone https://github.com/elizabethfuentes12/create-audio-video-embeddings
cd create-audio-video-embeddings/05-nova-multimodal-s3-vectors
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export AWS_REGION=us-east-1
npx -y aws-cdk@2.1150.0 bootstrap
npx -y aws-cdk@2.1150.0 deploy
```

Before each synth, `cdk.json` runs a `build` step that installs the pinned `boto3` from `lambdas/requirements.txt` into `build/boto3-layer/` as an ARM64 Lambda layer with `pip`, so the Lambdas don't depend on the SDK version bundled in the runtime.

Save the stack outputs in variables:

```bash
output() { aws cloudformation describe-stacks --stack-name NovaVideoSearchStack --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
BUCKET=$(output BucketName)
STATE_MACHINE=$(output StateMachineArn)
ASK_URL=$(output AskUrl)
POOL_ID=$(output UserPoolId)
CLIENT_ID=$(output UserPoolClientId)
```

## How do I index a video?

Upload an `.mp4` under the `video/` prefix (lowercase `.mp4`, no spaces in the name). This repo includes a sample video:

```bash
aws s3 cp ../04-retrieval/test-retrival/dev315.mp4 "s3://$BUCKET/video/dev315.mp4"
```

Each upload starts one execution. Check it (it takes a few minutes, depending on the video length):

```bash
aws stepfunctions list-executions --state-machine-arn "$STATE_MACHINE" --max-items 1 --query "executions[0].status"
```

When it shows `SUCCEEDED`, the segments are searchable. Nova Multimodal Embeddings accepts videos up to 2 hours and 2 GB in async mode.

A failed transcription doesn't fail the run. Check the output: `"transcript": false` means only video vectors were stored, without transcript text.

```bash
EXECUTION=$(aws stepfunctions list-executions --state-machine-arn "$STATE_MACHINE" --max-items 1 --query "executions[0].executionArn" --output text)
aws stepfunctions describe-execution --execution-arn "$EXECUTION" --query output --output text
```

Vector keys are `<video key>#video#<segment>` and `<video key>#transcript#<segment>`. Uploading the same key again overwrites them by segment, so a shorter replacement leaves the old extra segments behind, and deleting a video doesn't delete its vectors. Upload new versions under a new name.

## How do I ask a question?

The API accepts only Cognito ID tokens. Create a user (the password needs 12 or more characters with uppercase, lowercase, a number and a symbol) and get a token:

```bash
aws cognito-idp admin-create-user --user-pool-id "$POOL_ID" --username <your-email> \
  --user-attributes Name=email,Value=<your-email> Name=email_verified,Value=true --message-action SUPPRESS
aws cognito-idp admin-set-user-password --user-pool-id "$POOL_ID" --username <your-email> \
  --password '<your-password>' --permanent
ID_TOKEN=$(aws cognito-idp initiate-auth --client-id "$CLIENT_ID" --auth-flow USER_PASSWORD_AUTH \
  --auth-parameters USERNAME=<your-email>,PASSWORD='<your-password>' \
  --query AuthenticationResult.IdToken --output text)

curl -X POST "$ASK_URL" -H "Authorization: $ID_TOKEN" -H "Content-Type: application/json" \
  -d '{"question": "What is this talk about?", "video": "video/dev315.mp4", "top_k": 5}'
```

The request body:
- `question` (required): 1 to 1000 characters.
- `video` (optional): an S3 key such as `video/dev315.mp4`, to search only that video (S3 Vectors metadata filter on `source`).
- `top_k` (optional): 1 to 10, default 5.

The response has the `answer` and the `sources` it used (`source`, `start_s`, `end_s`, `content_type`, `distance`). Invalid input returns `400`, and a missing or invalid token returns `401`. The stage is throttled to 5 requests per second.

## What does it cost?

Nothing runs while idle except storage. You pay per use for Nova Multimodal Embeddings, Transcribe, S3 Vectors (storage, PUT and queries), Nova 2 Lite (tokens), Lambda, Step Functions and API Gateway. Check the [Amazon Bedrock](https://aws.amazon.com/bedrock/pricing/), [Amazon S3](https://aws.amazon.com/s3/pricing/) and [Amazon Transcribe](https://aws.amazon.com/transcribe/pricing/) pricing pages before indexing long videos.

## How do I run the tests?

```bash
python -m pytest -q
```

The tests synthesize the stack without AWS credentials and check the IAM policies, the bucket, the vector index, the Cognito authorizer, the state machine graph and both Lambda handlers with fake clients.

## How do I delete everything?

```bash
npx -y aws-cdk@2.1150.0 destroy
```

This deletes the bucket with its videos, the vector bucket and index, the user pool and the logs.

## How is it different from folders 01 to 04?

| | 01 to 04 | 05 |
|---|---|---|
| Video embeddings | ECS Fargate + FFmpeg frames + Titan Multimodal G1 (needs Docker) | Nova Multimodal Embeddings segmented async, audio and video combined |
| Vector store | Aurora Serverless v2 pgvector in a VPC with NAT gateways | S3 Vectors, no VPC |
| Answers | Claude / Nova Pro through a LangChain layer | Nova 2 Lite through the Converse API |
| Deploy | Four CDK apps in order | One CDK app |

## Security

See [CONTRIBUTING](../CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This library is licensed under the MIT-0 License. See the [LICENSE](../LICENSE) file.
