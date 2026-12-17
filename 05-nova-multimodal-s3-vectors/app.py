#!/usr/bin/env python3
import os

import aws_cdk as cdk

from stack import NovaVideoSearchStack

app = cdk.App()
# Nova Multimodal Embeddings runs in us-east-1 only.
NovaVideoSearchStack(app, "NovaVideoSearchStack", env=cdk.Environment(account=os.getenv("CDK_DEFAULT_ACCOUNT"), region="us-east-1"))
app.synth()
