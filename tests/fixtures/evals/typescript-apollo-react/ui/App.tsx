import { ApolloClient, HttpLink, InMemoryCache } from "@apollo/client";
import { ApolloProvider, useMutation, useQuery as useCatalog } from "@apollo/client/react";
import { CATALOG, PRICE, RESERVE } from "@/operations";

const client = new ApolloClient({
  link: new HttpLink({ uri: "https://market.example.test/graphql" }),
  cache: new InMemoryCache(),
});

function Availability() {
  const { data } = useCatalog(CATALOG);
  return <span>{data?.remaining}</span>;
}

function Reservation() {
  const [reserve] = useMutation(RESERVE, { client });
  return <button onClick={() => reserve()}>Reserve</button>;
}

function CachedPrice() {
  const { data } = useCatalog(PRICE, { fetchPolicy: "cache-only" });
  return <span>{data?.price}</span>;
}

export function App() {
  return (
    <ApolloProvider client={client}>
      <Availability />
      <Reservation />
      <CachedPrice />
    </ApolloProvider>
  );
}
