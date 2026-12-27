from typing import Annotated

import duckdb
from fastapi import FastAPI, HTTPException, Query

from clinical.query import REFUSAL_MESSAGE, count


def create_app(database_path: str) -> FastAPI:
    app = FastAPI()

    @app.get("/count")
    def count_endpoint(
        diagnosis: Annotated[str | None, Query()] = None,
        drug: Annotated[str | None, Query()] = None,
        lab: Annotated[str | None, Query()] = None,
        op: Annotated[str | None, Query()] = None,
        value: Annotated[str | None, Query()] = None,
        adult_at_drug_start: Annotated[bool | None, Query()] = None,
        lab_after_drug_start: Annotated[bool | None, Query()] = None,
    ) -> dict[str, int]:
        connection = duckdb.connect(database_path, read_only=True)
        try:
            try:
                result = count(
                    connection,
                    diagnosis=diagnosis,
                    drug=drug,
                    lab=lab,
                    op=op,
                    value=value,
                    adult_at_drug_start=adult_at_drug_start,
                    lab_after_drug_start=lab_after_drug_start,
                )
            except ValueError as error:
                if str(error) == REFUSAL_MESSAGE:
                    raise HTTPException(status_code=400, detail=REFUSAL_MESSAGE) from None
                raise HTTPException(status_code=400, detail="Invalid query parameters.") from None
            return {"count": result}
        finally:
            connection.close()

    return app
