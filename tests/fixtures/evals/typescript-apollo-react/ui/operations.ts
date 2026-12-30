import { gql } from "@apollo/client";
import { OPENING } from "./fragment";

export const CATALOG = gql`
  query Catalog { remaining: stock ...Opening }
  ${OPENING}
`;
export const RESERVE = gql`mutation Reserve { reserve }`;
export const PRICE = gql`query Price { price }`;
