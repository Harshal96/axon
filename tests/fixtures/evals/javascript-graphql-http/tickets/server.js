import express from "express";
import { ApolloServer } from "@apollo/server";
import { expressMiddleware } from "@as-integrations/express5";
import typeDefs from "./schema.graphql";

const app = express();
const server = new ApolloServer({ typeDefs });
await server.start();
app.use("/graphql", express.json(), expressMiddleware(server));
app.get("/health", function health(_req, res) { res.sendStatus(200); });
