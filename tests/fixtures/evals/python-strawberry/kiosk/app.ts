import express, { type Request, type Response } from "express";
import { ApolloClient, gql, HttpLink, InMemoryCache } from "@apollo/client";

const library = new ApolloClient({
  link: new HttpLink({ uri: "https://library.example.test/reading" }),
  cache: new InMemoryCache(),
});
const app = express();

async function currentTitle(_req: Request, res: Response) {
  const result = await library.query({ query: gql`query BookTitle { title }` });
  res.json(result.data);
}

async function renewBook(_req: Request, res: Response) {
  const result = await library.mutate({ mutation: gql`mutation RenewBook { renew }` });
  res.json(result.data);
}

app.get("/title", currentTitle);
app.post("/renew", renewBook);
