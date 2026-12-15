
import boto3
from typing import List
ssm = boto3.client("ssm")

MAX_K = 20
FILTER_KEYS = ("source", "content_type")
SIMILARITY_SQL = {
    "l2": ("SELECT *, embedding <-> CAST(:vector AS vector) AS distance", "ORDER BY distance"),
    "cosine": ("SELECT *, 1 - (embedding <=> CAST(:vector AS vector)) AS similarity", "ORDER BY similarity desc"),
}


class AuroraPostgres:
    def __init__(self, cluster_arn, database_name, credentials_arn):
        self.cluster_arn = cluster_arn
        self.credentials_arn = credentials_arn
        self.database_name = database_name
        self.client = boto3.client("rds-data")

    def execute_statement(self, sql, parameters=None):
        response = self.client.execute_statement(
            resourceArn=self.cluster_arn,
            secretArn=self.credentials_arn,
            sql=sql,
            database=self.database_name,
            parameters=parameters or [],
            formatRecordsAs="JSON",
        )
        del response["ResponseMetadata"]
        return response

    def similarity_search(self, vector, how="cosine", k=5, filter:List=[]):
        if how not in SIMILARITY_SQL:
            raise ValueError(f"how must be one of {list(SIMILARITY_SQL)}")
        try:
            k = min(max(int(k), 1), MAX_K)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"k must be an integer between 1 and {MAX_K}")

        parameters = [
            {"name": "vector", "value": {"stringValue": str(list(vector))}},
            {"name": "k", "value": {"longValue": k}},
        ]
        where = []
        for i, f in enumerate(filter or []):
            if f["key"] not in FILTER_KEYS:
                raise ValueError(f"filter key must be one of {FILTER_KEYS}")
            where.append(f"{f['key']} = :f{i}")
            parameters.append({"name": f"f{i}", "value": {"stringValue": str(f["value"])}})

        select, order = SIMILARITY_SQL[how]
        where_sql = f" WHERE {' AND '.join(where)}" if where else ""
        sql = f"{select} FROM bedrock_integration.knowledge_bases{where_sql} {order} LIMIT :k"
        return self.execute_statement(sql, parameters)


def get_ssm_parameter(name):
    response = ssm.get_parameter(Name=name, WithDecryption=True)
    return response["Parameter"]["Value"]