
from aws_cdk import (
    aws_apigateway as apg,
    Stack,
    aws_lambda as _lambda
)

from constructs import Construct



class WebhookApi(Construct):

    def __init__(self, scope: Construct, construct_id: str,lambda_function:_lambda.Function, cognito, allowed_origins,  **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
    
        cors = dict(allow_origins=allowed_origins, allow_methods=["POST", "OPTIONS"], allow_headers=["Content-Type", "Authorization"])

        api = apg.RestApi(self, "videorag")
        api.root.add_cors_preflight(**cors)

        retriever = api.root.add_resource("retrieve",  default_integration=apg.LambdaIntegration(lambda_function, allow_test_invoke=False))

        auth = apg.CognitoUserPoolsAuthorizer(self, "apiauthorizer", cognito_user_pools=[cognito])
        retriever.add_method("POST", authorizer=auth, authorization_type=apg.AuthorizationType.COGNITO)
        retriever.add_cors_preflight(**cors)

        self.retrieve_api_url = api.url_for_path("/retrieve")
