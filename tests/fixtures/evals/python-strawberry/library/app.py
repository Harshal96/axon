from fastapi import FastAPI
from strawberry.fastapi import GraphQLRouter

from library.schema import schema

app = FastAPI()
router = GraphQLRouter(schema)
app.include_router(router, prefix="/reading")
