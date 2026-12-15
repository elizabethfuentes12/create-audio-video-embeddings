# Retrieval API for Audio/Video Embeddings

This CDK project creates a retrieval API for searching and querying embeddings generated from audio and video files. The infrastructure includes:

- An API Gateway REST API protected by a Cognito authorizer (ID token required, no self sign-up)
- Lambda functions for retrieval operations
- Integration with the Aurora PostgreSQL vector database
- User authentication via Amazon Cognito (required on every request)

This is the fourth and final component of the audio/video embeddings processing application, following the ECS cluster, Aurora PostgreSQL vector database, and audio/video workflow stacks.

## Application Overview

This stack creates an API that allows users to search and retrieve information from the audio and video embeddings stored in the Aurora PostgreSQL vector database. The API supports:

- Semantic search using vector similarity
- Multimodal retrieval (text and images)
- Filtering by content type and source
- Integration with Amazon Bedrock for generative AI responses

The retrieval system enables users to:
- Find relevant content based on natural language queries
- Retrieve specific segments of audio/video content
- Generate AI-powered responses based on the retrieved content
- Access content through an authenticated API (Cognito ID token required)

## Key Components

- **API Gateway**: Provides REST API endpoints for retrieval operations
- **Lambda Functions**: Process retrieval requests and generate responses
- **Integration with Aurora PostgreSQL**: Performs vector similarity searches
- **Amazon Bedrock Integration**: Generates AI responses based on retrieved content

## Prerequisites

- AWS CLI configured with appropriate credentials
- Python 3.8 or later
- Node.js 14.x or later (for CDK)
- AWS CDK Toolkit installed (`npm install -g aws-cdk`)
- The previous stacks must be deployed in this order:
  1. ECS cluster (01-ecs-cluster)
  2. Aurora PostgreSQL vector database (02-aurora-pg-vector)
  3. Audio/video workflow (03-audio-video-workflow), needed to have data to query; this stack's synth only reads `/videopgvector/cluster_arn`, `/videopgvector/secret_arn` and `/videopgvector/video_table_name` from SSM (written by 02)

## Project Setup

The initialization process creates a virtualenv within this project, stored under the `.venv` directory.

### Create and Activate Virtual Environment

**MacOS/Linux:**

```bash
# Create virtual environment
python3 -m venv .venv

# Activate virtual environment
source .venv/bin/activate
```

**Windows:**

```cmd
# Create virtual environment
python -m venv .venv

# Activate virtual environment
.venv\Scripts\activate.bat
```

### Install Dependencies

Once the virtualenv is activated, install the required dependencies:

```bash
pip install -r requirements.txt
```

## Deployment

The stack is named `RetrievalStack`. If this is your first CDK deployment in the account/region, run `cdk bootstrap aws://<account-id>/<region>` first.

### Configure Deployment Region (Optional)

By default, the application deploys to the us-west-2 region. To deploy to a different region:

```bash
export AWS_DEFAULT_REGION=your-preferred-region
```

If `AWS_REGION` is also exported, the AWS CLI uses it instead of `AWS_DEFAULT_REGION`, so unset it or set both to the same Region.

Use a US Region only. Answers are generated with the `us.amazon.nova-2-lite-v1:0` cross-Region inference profile, which works only from US Regions.

### Configure the Allowed Origin (Optional)

The API accepts browser (CORS) requests from one origin, `http://localhost:3000` by default. To allow your frontend instead:

```bash
cdk deploy -c allowed_origin=https://your-frontend.example.com
```

### Deploy the Retrieval API Stack

```bash
# Synthesize CloudFormation template to review changes
cdk synth

# Deploy the stack
cdk deploy
```

During deployment, you'll be prompted to confirm the IAM changes. Review them and type 'y' to proceed.

  ![Diagram](image/retrieval_deployment.png)

### Verify Deployment

After deployment, you can verify the resources in the AWS Management Console:
- API Gateway REST API in the API Gateway console
- Lambda functions in the Lambda console
- SSM parameters in the Systems Manager Parameter Store:
  - `/videopgvector/api_retrieve`: Contains the API endpoint URL
  - `/videopgvector/lambda_retreval_name`: Contains the retrieval Lambda function name
  - `/videopgvector/user_pool_id`: Contains the Cognito user pool ID
  - `/videopgvector/app_client_id`: Contains the Cognito app client ID
  
  ![Diagram](image/retrieval_done.png)

## Using the API

### Making API Requests

Every request needs a Cognito **ID token** (not the access token) in the `Authorization` header, with no `Bearer` prefix. Without a valid ID token the API returns 401. Self sign-up is disabled, so an administrator creates each user. The notebooks [apis/test.webook.ipynb](apis/test.webook.ipynb) and [test-retrival/02_test_webook.ipynb](test-retrival/02_test_webook.ipynb) create a user in the pool, sign in with `USER_PASSWORD_AUTH` and send the token:

```python
headers = {"Authorization": auth["AuthenticationResult"]["IdToken"]}
requests.post(api_url, json=request_body, headers=headers)
```

To do the same from the command line, read the pool ID, app client ID and API URL from the SSM parameters listed above, then create a user and get a token:

```bash
aws cognito-idp admin-create-user --user-pool-id <user-pool-id> --username <your-email> \
  --user-attributes Name=email,Value=<your-email> Name=email_verified,Value=true --message-action SUPPRESS
aws cognito-idp admin-set-user-password --user-pool-id <user-pool-id> --username <your-email> \
  --password '<your-password>' --permanent
ID_TOKEN=$(aws cognito-idp initiate-auth --client-id <app-client-id> --auth-flow USER_PASSWORD_AUTH \
  --auth-parameters USERNAME=<your-email>,PASSWORD='<your-password>' \
  --query AuthenticationResult.IdToken --output text)

curl -X POST "<api-url>" -H "Authorization: $ID_TOKEN" -H "Content-Type: application/json" \
  -d '{"query": "your search query", "k": 5}'
```

Response codes:
- `200`: success
- `400`: invalid input (bad JSON, empty or too long `query` (over 1000 characters), `how` not allowed, `k` not an integer, unknown `method`)
- `401`: missing or invalid token (an access token also returns 401)
- `403`: any method other than POST, such as GET (only `POST /retrieve` and the CORS preflight exist)
- `500`: generic "Internal server error"

API Gateway stops a request after 29 seconds and returns 504, even though the Lambda function has a longer timeout. Slow `retrieve_generate` calls can hit this limit.

The API supports the following endpoints:

#### POST /retrieve

Retrieves relevant content based on a query.

**Request Body:**
```json
{
  "query": "Your search query here",
  "video_id": "optional-video-id",
  "content_type": "optional-content-type",
  "how": "cosine",
  "k": 5
}
```

**Parameters:**
- `query`: The search query text (1 to 1000 characters)
- `video_id` (optional): Filter results by specific video ID
- `content_type` (optional): Filter by content type (text or image)
- `how` (optional): Similarity method, `cosine` (default) or `l2`. Any other value returns 400
- `k` (optional): Number of results to return, from 1 to 20 (default 5; larger values are capped at 20, a non-integer returns 400)

**Response:**
```json
{
  "docs": [
    {
      "page_content": "Content text or image URL",
      "metadata": {
        "source": "Source identifier",
        "content_type": "text or image",
        "similarity": 0.95
      }
    }
  ]
}
```

#### POST /retrieve (with method=retrieve_generate)

Retrieves content and generates an AI response.

**Request Body:**
```json
{
  "method": "retrieve_generate",
  "query": "Your question here",
  "video_id": "optional-video-id"
}
```

**Additional Parameters:**
- `method`: Set to "retrieve_generate" to use this endpoint

The answer is generated with Amazon Nova 2 Lite (`us.amazon.nova-2-lite-v1:0`), set by the stack. A `model_id` in the request is ignored.

**Response:**
```json
{
  "response": "AI-generated response based on retrieved content",
  "docs": "Retrieved documents used for generation"
}
```

## Architecture Details

This stack creates a serverless API with the following components:

1. **API Gateway REST API**: Provides HTTP endpoints for retrieval operations
2. **Lambda Functions**:
   - `retrieval`: Performs vector similarity searches and generates responses
3. **Integration with Aurora PostgreSQL**: Executes vector similarity searches
4. **Integration with Amazon Bedrock**: Generates AI responses based on retrieved content

## Cost Considerations

This stack creates resources that may incur AWS charges:
- API Gateway requests
- Lambda function invocations
- Amazon Bedrock model invocations

Consider using the AWS Pricing Calculator to estimate costs before deployment.

## Useful Commands

* `cdk ls`          List all stacks in the app
* `cdk synth`       Emits the synthesized CloudFormation template
* `cdk deploy`      Deploy this stack to your default AWS account/region
* `cdk diff`        Compare deployed stack with current state
* `cdk docs`        Open CDK documentation
* `cdk destroy`     Remove the stack from your account/region when no longer needed

## Next Steps

After deploying this retrieval API stack, you can:
1. Develop a frontend application to interact with the API
2. Enhance the retrieval logic for specific use cases
3. Implement additional API endpoints for specialized queries
4. Integrate with other AWS services for extended functionality

## Troubleshooting

If you encounter issues during deployment:

1. Check your AWS credentials and permissions
2. Verify that the prerequisite stacks were deployed successfully
3. Review the CloudFormation events in the AWS Console for detailed error messages
4. Check the CloudWatch Logs for Lambda functions and API Gateway

## Security

This infrastructure is designed with security best practices in mind:
- API authentication using Cognito (ID token required, no self sign-up)
- CORS limited to a single allowed origin
- Parameterized SQL, with `how` and filter keys restricted to an allowlist
- Least privilege IAM permissions
- Secure credential management
- Encryption for data at rest and in transit

Review the generated CloudFormation template before deployment to ensure it meets your security requirements.
