import aws_lambda_functions.saved_lots_upsert as upsert


def test_sale_result_columns_survive_feed_upserts():
    for column in (
        "sale_history",
        "sale_status",
        "sale_date",
        "purchase_price",
        "sale_history_fetched_at",
    ):
        assert column in upsert.EXCLUDED_COLUMNS
        assert column not in upsert.UPSERT_COLUMNS
    assert "sale_history" not in upsert._merge_sql(replace=True)
    assert "sale_history" not in upsert._merge_sql(replace=False)
    assert "sale_history" not in upsert._MERGE_REPLACE_SQL
    assert "purchase_price" not in upsert._MERGE_SQL
