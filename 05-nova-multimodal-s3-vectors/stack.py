import json
from pathlib import Path

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigateway as apigw,
    aws_cognito as cognito,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_s3 as s3,
    aws_s3vectors as s3vectors,
    aws_stepfunctions as sfn,
)
from constructs import Construct

HERE = Path(__file__).parent
LAYER_DIR = HERE / "build" / "boto3-layer"
EMBED_MODEL_ID = "amazon.nova-2-multimodal-embeddings-v1:0"
ANSWER_MODEL_ID = "us.amazon.nova-2-lite-v1:0"  # Nova 2 Lite has no on-demand access: Converse needs an inference profile
ANSWER_PROFILE_REGIONS = ("us-east-1", "us-east-2", "us-west-2")  # destination regions of the US profile
DIMENSION = 1024
SEGMENT_SECONDS = 15


class NovaVideoSearchStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        bucket = s3.Bucket(
            self, "Media",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            event_bridge_enabled=True,
            removal_policy=RemovalPolicy.DESTROY,
            auto_delete_objects=True,
        )

        vector_bucket = s3vectors.CfnVectorBucket(self, "VectorBucket")
        vector_bucket.apply_removal_policy(RemovalPolicy.DESTROY)
        index = s3vectors.CfnIndex(
            self, "SegmentsIndex",
            vector_bucket_arn=vector_bucket.attr_vector_bucket_arn,
            index_name="video-segments",
            data_type="float32",
            dimension=DIMENSION,
            distance_metric="cosine",
            metadata_configuration=s3vectors.CfnIndex.MetadataConfigurationProperty(non_filterable_metadata_keys=["transcript"]),
        )
        index.apply_removal_policy(RemovalPolicy.DESTROY)

        embed_model_arn = f"arn:{self.partition}:bedrock:{self.region}::foundation-model/{EMBED_MODEL_ID}"
        answer_profile_arn = f"arn:{self.partition}:bedrock:{self.region}:{self.account}:inference-profile/{ANSWER_MODEL_ID}"
        answer_model_arns = [
            f"arn:{self.partition}:bedrock:{r}::foundation-model/{ANSWER_MODEL_ID.split('.', 1)[1]}" for r in ANSWER_PROFILE_REGIONS
        ]
        boto3_layer = lambda_.LayerVersion(
            self, "Boto3Layer",
            code=lambda_.Code.from_asset(str(LAYER_DIR)),
            compatible_runtimes=[lambda_.Runtime.PYTHON_3_13],
            compatible_architectures=[lambda_.Architecture.ARM_64],
        )

        def function(name: str, folder: str, timeout: Duration, env: dict) -> lambda_.Function:
            return lambda_.Function(
                self, name,
                runtime=lambda_.Runtime.PYTHON_3_13,
                architecture=lambda_.Architecture.ARM_64,
                handler="lambda_function.lambda_handler",
                code=lambda_.Code.from_asset(str(HERE / "lambdas" / folder)),
                layers=[boto3_layer],
                memory_size=1024,
                timeout=timeout,
                environment={"INDEX_ARN": index.attr_index_arn, "EMBED_MODEL_ID": EMBED_MODEL_ID, "DIMENSION": str(DIMENSION), **env},
                log_group=logs.LogGroup(self, f"{name}Logs", retention=logs.RetentionDays.ONE_WEEK, removal_policy=RemovalPolicy.DESTROY),
            )

        def objects(*prefixes: str) -> list[str]:
            return [bucket.arn_for_objects(f"{p}/*") for p in prefixes]

        write_fn = function("WriteVectors", "write_vectors", Duration.minutes(15), {})
        write_fn.add_to_role_policy(iam.PolicyStatement(actions=["s3:GetObject"], resources=objects("embeddings", "transcripts")))
        write_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:ListBucket"], resources=[bucket.bucket_arn],
            conditions={"StringLike": {"s3:prefix": "embeddings/*"}},
        ))
        write_fn.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[embed_model_arn]))
        write_fn.add_to_role_policy(iam.PolicyStatement(actions=["s3vectors:PutVectors"], resources=[index.attr_index_arn]))

        query_fn = function("Query", "query", Duration.seconds(29), {"ANSWER_MODEL_ID": ANSWER_MODEL_ID})
        query_fn.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[embed_model_arn, answer_profile_arn]))
        # The profile routes to the foundation model in its destination regions; allow only calls made through it.
        query_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["bedrock:InvokeModel"], resources=answer_model_arns,
            conditions={"StringEquals": {"bedrock:InferenceProfileArn": answer_profile_arn}},
        ))
        query_fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3vectors:QueryVectors", "s3vectors:GetVectors"], resources=[index.attr_index_arn],
        ))

        state_machine = sfn.StateMachine(
            self, "IngestVideo",
            definition_body=sfn.DefinitionBody.from_string(json.dumps(ingest_definition())),
            definition_substitutions={
                "Bucket": bucket.bucket_name,
                "EmbedModelId": EMBED_MODEL_ID,
                "WriteFunction": write_fn.function_arn,
            },
            timeout=Duration.hours(3),
        )
        # Bedrock and Transcribe read the video and write their results with this role's permissions.
        state_machine.add_to_role_policy(iam.PolicyStatement(actions=["s3:GetObject"], resources=objects("video")))
        state_machine.add_to_role_policy(iam.PolicyStatement(actions=["s3:PutObject"], resources=objects("embeddings", "transcripts")))
        async_invoke_arn = f"arn:{self.partition}:bedrock:{self.region}:{self.account}:async-invoke/*"
        # StartAsyncInvoke is authorized as bedrock:InvokeModel on the model AND on the async-invoke resource.
        state_machine.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[embed_model_arn, async_invoke_arn]))
        state_machine.add_to_role_policy(iam.PolicyStatement(actions=["bedrock:GetAsyncInvoke"], resources=[async_invoke_arn]))
        # StartTranscriptionJob supports no resource-level permissions; scope it to this bucket instead.
        state_machine.add_to_role_policy(iam.PolicyStatement(
            actions=["transcribe:StartTranscriptionJob"], resources=["*"],
            conditions={"StringEquals": {"transcribe:OutputBucketName": bucket.bucket_name}},
        ))
        state_machine.add_to_role_policy(iam.PolicyStatement(
            actions=["transcribe:GetTranscriptionJob"],
            resources=[f"arn:{self.partition}:transcribe:{self.region}:{self.account}:transcription-job/*"],
        ))
        write_fn.grant_invoke(state_machine)

        events.Rule(
            self, "OnVideoUpload",
            event_pattern=events.EventPattern(
                source=["aws.s3"],
                detail_type=["Object Created"],
                detail={"bucket": {"name": [bucket.bucket_name]}, "object": {"key": events.Match.wildcard("video/*.mp4")}},
            ),
            targets=[targets.SfnStateMachine(state_machine)],
        )

        user_pool = cognito.UserPool(
            self, "Users",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(email=True),
            password_policy=cognito.PasswordPolicy(min_length=12),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            removal_policy=RemovalPolicy.DESTROY,
        )
        client = user_pool.add_client("Client", auth_flows=cognito.AuthFlow(user_password=True, user_srp=True), generate_secret=False)

        api = apigw.RestApi(
            self, "Api",
            deploy_options=apigw.StageOptions(throttling_rate_limit=5, throttling_burst_limit=10),
        )
        api.root.add_resource("ask").add_method(
            "POST",
            apigw.LambdaIntegration(query_fn),
            authorizer=apigw.CognitoUserPoolsAuthorizer(self, "Authorizer", cognito_user_pools=[user_pool]),
            authorization_type=apigw.AuthorizationType.COGNITO,
        )

        CfnOutput(self, "BucketName", value=bucket.bucket_name)
        CfnOutput(self, "StateMachineArn", value=state_machine.state_machine_arn)
        CfnOutput(self, "AskUrl", value=api.url_for_path("/ask"))
        CfnOutput(self, "UserPoolId", value=user_pool.user_pool_id)
        CfnOutput(self, "UserPoolClientId", value=client.user_pool_client_id)


def poll(prefix: str, get: dict, done: str, failed: str, fatal: bool = True) -> dict:
    """Wait -> Get -> Choice loop for an async job; the branch ends with {"status": ...}."""
    states = {
        f"Wait{prefix}": {"Type": "Wait", "Seconds": 30, "Next": f"Get{prefix}"},
        f"Get{prefix}": {**get, "Next": f"{prefix}Done?"},
        f"{prefix}Done?": {
            "Type": "Choice",
            "Choices": [
                {"Condition": f"{{% $states.input.status = '{done}' %}}", "Next": f"{prefix}Completed"},
                {"Condition": f"{{% $states.input.status = '{failed}' %}}", "Next": f"{prefix}Failed" if fatal else f"{prefix}Completed"},
            ],
            "Default": f"Wait{prefix}",
        },
        f"{prefix}Completed": {"Type": "Succeed"},
    }
    if fatal:
        states[f"{prefix}Failed"] = {"Type": "Fail", "Error": f"{prefix}Failed"}
    return states


def ingest_definition() -> dict:
    video_uri = "'s3://' & $states.input.detail.bucket.name & '/' & $states.input.detail.object.key"
    run = "$states.context.Execution.Name"
    embedding = {
        "StartAt": "StartEmbedding",
        "States": {
            "StartEmbedding": {
                "Type": "Task",
                "Resource": "arn:aws:states:::aws-sdk:bedrockruntime:startAsyncInvoke",
                "Arguments": {
                    "ModelId": "${EmbedModelId}",
                    "ModelInput": {
                        "schemaVersion": "nova-multimodal-embed-v1",
                        "taskType": "SEGMENTED_EMBEDDING",
                        "segmentedEmbeddingParams": {
                            "embeddingPurpose": "GENERIC_INDEX",
                            "embeddingDimension": DIMENSION,
                            "video": {
                                "format": "mp4",
                                "embeddingMode": "AUDIO_VIDEO_COMBINED",
                                "source": {"s3Location": {"uri": f"{{% {video_uri} %}}"}},
                                "segmentationConfig": {"durationSeconds": SEGMENT_SECONDS},
                            },
                        },
                    },
                    "OutputDataConfig": {"S3OutputDataConfig": {"S3Uri": f"{{% 's3://${{Bucket}}/embeddings/' & {run} & '/' %}}"}},
                },
                "Output": {"arn": "{% $states.result.InvocationArn %}"},
                "Retry": [{
                    "ErrorEquals": ["BedrockRuntime.ThrottlingException", "BedrockRuntime.ServiceQuotaExceededException"],
                    "IntervalSeconds": 30, "BackoffRate": 2, "MaxAttempts": 6,
                }],
                "Next": "WaitEmbedding",
            },
            **poll("Embedding", {
                "Type": "Task",
                "Resource": "arn:aws:states:::aws-sdk:bedrockruntime:getAsyncInvoke",
                "Arguments": {"InvocationArn": "{% $states.input.arn %}"},
                "Output": {"arn": "{% $states.input.arn %}", "status": "{% $states.result.Status %}"},
            }, "Completed", "Failed"),
        },
    }
    transcript = {
        "StartAt": "StartTranscription",
        "States": {
            "StartTranscription": {
                "Type": "Task",
                "Resource": "arn:aws:states:::aws-sdk:transcribe:startTranscriptionJob",
                "Arguments": {
                    "TranscriptionJobName": f"{{% {run} %}}",
                    "IdentifyLanguage": True,
                    "Media": {"MediaFileUri": f"{{% {video_uri} %}}"},
                    "MediaFormat": "mp4",
                    "OutputBucketName": "${Bucket}",
                    "OutputKey": f"{{% 'transcripts/' & {run} & '.json' %}}",
                },
                "Output": {"job": f"{{% {run} %}}"},
                "Retry": [{"ErrorEquals": ["Transcribe.LimitExceededException"], "IntervalSeconds": 30, "BackoffRate": 2, "MaxAttempts": 6}],
                "Catch": [{"ErrorEquals": ["States.ALL"], "Output": {"status": "FAILED"}, "Next": "TranscriptionCompleted"}],
                "Next": "WaitTranscription",
            },
            **poll("Transcription", {
                "Type": "Task",
                "Resource": "arn:aws:states:::aws-sdk:transcribe:getTranscriptionJob",
                "Arguments": {"TranscriptionJobName": "{% $states.input.job %}"},
                "Output": {"job": "{% $states.input.job %}", "status": "{% $states.result.TranscriptionJob.TranscriptionJobStatus %}"},
            }, "COMPLETED", "FAILED", fatal=False),
        },
    }
    return {
        "Comment": "Embed a video with Nova Multimodal Embeddings, transcribe it, and store the segments in S3 Vectors",
        "QueryLanguage": "JSONata",
        "StartAt": "EmbedAndTranscribe",
        "States": {
            "EmbedAndTranscribe": {
                "Type": "Parallel",
                "Branches": [embedding, transcript],
                "Output": {
                    "bucket": "{% $states.input.detail.bucket.name %}",
                    "key": "{% $states.input.detail.object.key %}",
                    "embeddings_prefix": f"{{% 'embeddings/' & {run} & '/' %}}",
                    "transcript_key": f"{{% 'transcripts/' & {run} & '.json' %}}",
                    "transcript_ok": "{% $states.result[1].status = 'COMPLETED' %}",
                },
                "Next": "WriteVectors",
            },
            "WriteVectors": {
                "Type": "Task",
                "Resource": "arn:aws:states:::lambda:invoke",
                "Arguments": {"FunctionName": "${WriteFunction}", "Payload": "{% $states.input %}"},
                "Output": "{% $states.result.Payload %}",
                "Retry": [{"ErrorEquals": ["Lambda.ServiceException", "Lambda.TooManyRequestsException"], "MaxAttempts": 3}],
                "End": True,
            },
        },
    }
