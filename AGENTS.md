# create-audio-video-embeddings

Five CDK (Python) apps that build a pipeline for audio/video embeddings with Amazon Bedrock and Aurora PostgreSQL (pgvector), plus retrieval notebooks.

## Structure
- `00-master-stack/` master stack (needs a `lib/` package that is not in the repo; `lib/` is gitignored).
- `01-ecs-cluster/` VPC + ECS cluster; publishes SSM parameters under `/videopgvector/`.
- `02-aurora-pg-vector/` Aurora pgvector; reads the VPC id from SSM (needs stack 01 deployed).
- `03-audio-video-workflow/` Step Functions / SQS workflow; also reads SSM parameters.
- `04-retrieval/` retrieval API and test notebooks.
- `scripts/check-no-secrets.sh` scans staged changes (or `--all` for the tree) for account IDs and keys.

## Commands
- Per app: `python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt`, then `AWS_PROFILE=<your-profile> cdk synth` / `cdk deploy`.
- Tests: `python -m pytest` inside an app (01 passes offline; 02 and 03 need credentials and the SSM parameters).
- Secret scan: `scripts/check-no-secrets.sh` before each commit.
- Deploy order: 01, then 02, then 03 and 04 (02/03/04 read `/videopgvector/*` SSM parameters at synth time). `03` also needs Docker running because it builds `container/` as an image asset; `cdk synth` of 00 fails without the gitignored `lib/` package.

## Conventions
- Never commit account IDs, keys or real profile names. Use `<account-id>`, `<your-profile>`, `CDK_DEFAULT_ACCOUNT`, `AWS_PROFILE`.
- `cdk.context.json` and `.DS_Store` are gitignored (the context holds account-specific lookups).
- Apps take the account from STS (02, 03) or `CDK_DEFAULT_ACCOUNT` (00); region from `AWS_DEFAULT_REGION` (default us-west-2).

## State
- READMEs were checked against the code: SSM names (`/videopgvector/...`), stack names (`VPC-ECS-CLUSTER-STACK`, `AURORA-PGVEC-STACK`, `WORKFLOW-STACK`, `RetrievalStack`), default region us-west-2, upload prefix `video/`, test folder `04-retrieval/test-retrival/` (sic), and 04 has no Cognito authorizer wired. Keep them in sync when code changes.
- PR #1 removed committed `cdk.context.json` files and cleared notebook cells that showed account ARNs. Git history of older commits still contains the IDs; it was not rewritten.
