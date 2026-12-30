import axios from "axios";

export function queueLength() {
  return fetch("https://tickets.example.test/graphql", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query: `query Waiting { queueLength }` }),
  });
}

export function assignTicket() {
  return axios.post("https://tickets.example.test/graphql", {
    query: `mutation Assign { takeNext }`,
  });
}

export function ready() {
  return fetch("https://tickets.example.test/health");
}
