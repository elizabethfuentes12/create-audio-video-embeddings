from aws_cdk import (
    Duration,
    Stack,
    aws_iam as iam,
    aws_lambda,
    Size,
    aws_events as events,
    aws_events_targets as targets,
    aws_lambda_event_sources as lambda_event_sources,
    aws_s3 as s3,
)

from constructs import Construct

BASE_LAMBDA_CONFIG = dict(
    timeout=Duration.seconds(900),
    memory_size=256,
    runtime=aws_lambda.Runtime.PYTHON_3_13,
    architecture=aws_lambda.Architecture.ARM_64,
    tracing=aws_lambda.Tracing.ACTIVE,
)

from layers import LangchainCore

MODEL_ID = "us.amazon.nova-2-lite-v1:0"
EMBEDDINGS_MODEL_ID = "amazon.titan-embed-image-v1"


class Lambdas(Construct):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # ======================================================================
        # Lambda  retriveal
        # ======================================================================

        lc_layer = LangchainCore(self, "LangchainCore")

        self.retrieval = aws_lambda.Function(
            self,
            "retrieval",
            handler="lambda_function.lambda_handler",
            layers=[lc_layer.layer],
            code=aws_lambda.Code.from_asset("./lambdas/code/retrieval"),
            **BASE_LAMBDA_CONFIG
        )

        stack = Stack.of(self)
        self.retrieval.add_environment(key="MODEL_ID", value=MODEL_ID)
        self.retrieval.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[
                    f"arn:aws:bedrock:{stack.region}::foundation-model/{EMBEDDINGS_MODEL_ID}",
                    f"arn:aws:bedrock:{stack.region}:{stack.account}:inference-profile/{MODEL_ID}",
                    # the us. inference profile routes to the model in any US Region
                    f"arn:aws:bedrock:*::foundation-model/{MODEL_ID.split('.', 1)[1]}",
                ],
            )
        )
