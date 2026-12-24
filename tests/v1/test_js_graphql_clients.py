"""Execution evidence for JavaScript GraphQL clients."""

from pathlib import Path

import pytest

from axon.v1.graphql_inputs import InvocationInput
from axon.v1.indexer import index_repo
from axon.v1.js_graphql_clients import discover_clients
from axon.v1.models import symbol_node_id
from axon.v1.parse_graphql import parse_graphql
from axon.v1.parse_javascript import parse_javascript

pytestmark = pytest.mark.tier1


def _discover(tmp_path: Path, sources: dict[str, str]) -> list[InvocationInput]:
    files = []
    for name, content in sources.items():
        source = tmp_path / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(content)
        if source.suffix != ".json":
            parser = parse_graphql if source.suffix == ".graphql" else parse_javascript
            parsed = parser(name, content)
            assert not parsed.diagnostics
            files.append(parsed)
    owners = {f.path: ("service", f.path.split("/")[0]) for f in files}
    return discover_clients(tmp_path, "repo", files, owners)


def test_unowned_modules_do_not_share_a_provider(tmp_path: Path) -> None:
    files = []
    sources = {
        "first/main.tsx": """import {ApolloClient, ApolloProvider} from '@apollo/client';
const client = new ApolloClient({uri: 'https://first.test/graphql'});
function Root(){ return <ApolloProvider client={client}><Home /></ApolloProvider>; }""",
        "second/home.ts": """import {useQuery,gql} from '@apollo/client';
function Home(){ return useQuery(gql`query Detail { title }`); }""",
    }
    for path, source in sources.items():
        (tmp_path / path).parent.mkdir()
        (tmp_path / path).write_text(source)
        files.append(parse_javascript(path, source))
    (call,) = discover_clients(tmp_path, "suite", files, {})
    assert not call.uri and call.documents


def test_context_through_link_chain_aliases_and_composed_fragments(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "tsconfig.json": """{
            // Project-relative path mapping
            "compilerOptions": {"baseUrl": ".", "paths": {"~/*": ["ui/*"]},}
        }""",
            "ui/main.tsx": """import {ApolloProvider as Provider} from '@apollo/client/react';
import api from '~/client';
function Root() { return <Provider client={api}><Page /></Provider>; }""",
            "ui/config/index.ts": "export default {url: import.meta.env.PUBLIC_API};",
            "ui/client.ts": """import {ApolloClient, from, split, HttpLink} from '@apollo/client';
import {BatchHttpLink} from '@apollo/client/link/batch-http';
import settings from '~/config';
const uri = settings.url ? `${settings.url}/graphql` : '/graphql';
const link = split(predicate, new HttpLink({uri}), new BatchHttpLink({uri}));
export default new ApolloClient({link: from([monitor, auth.concat(link)])});""",
            "ui/fields.ts": """import gql from 'graphql-tag';
export const fields = gql`fragment Fields on Item { name }`;""",
            "ui/docs.ts": """import {gql as tag} from '@apollo/client';
import {fields} from './fields';
export const list = tag`query List { items { ...Fields } }
${fields}`;
export const unused = tag`query Unused { version }`;""",
            "ui/barrel.ts": "export {list as allItems} from '~/docs';",
            "ui/page.ts": """import {useQuery as read, useApolloClient} from '@apollo/client/react';
import {allItems} from '~/barrel';
export function Page() {
    const api = useApolloClient();
    read(allItems, {skip: isHidden});
    return api.query({query: allItems});
}""",
            "other/main.tsx": """import {ApolloClient, ApolloProvider} from '@apollo/client';
const client = new ApolloClient({uri: '/unrelated'});
function Root() {return <ApolloProvider client={client}/>;}""",
        },
    )
    assert [(c.via, c.conditional) for c in calls] == [("useQuery", True), ("client.query", False)]
    for c in calls:
        assert (c.uri, c.uri_ref) == ("/graphql", "env:PUBLIC_API")
        assert c.caller_id == symbol_node_id("repo", "ui/page.ts", "Page")
        assert [(d.path, d.line) for d in c.documents] == [("ui/docs.ts", 3), ("ui/fields.ts", 2)]
        assert "query List" in c.documents[0].text and "${" not in c.documents[0].text
        assert {"ui/main.tsx", "ui/config/index.ts", "ui/client.ts"} <= set(c.dependencies)
        assert "ui/client.ts:5" in c.evidence


def test_wrapper_arguments_dynamic_imports_and_object_choices(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/docs.ts": """import {gql} from '@apollo/client';
export const first = gql`query A { a }`;
export const second = gql`query B { b }`;
export const polling = {active: {query: first}} as const;""",
            "ui/wrapper.ts": """import {useQuery} from '@apollo/client/react';
export function run({query: document}) { return useQuery(document); }""",
            "ui/page.ts": """import {ApolloClient, useQuery} from '@apollo/client';
import {run as execute} from './wrapper';
import {first, second, polling} from './docs';
const api = new ApolloClient({uri: '/graphql'});
const load = (client, query) => client.query({query});
export async function Page() {
    const {active} = polling;
    useQuery(active.query);
    execute({query: first});
    execute({query: second});
    load(api, second);
    const {first: a} = await import('./docs');
    await api.query<Result>({query: a});
    useQuery(a ? first : second);
}""",
        },
    )
    assert [(c.file, c.line, c.documents[0].text, c.conditional) for c in calls] == [
        ("ui/wrapper.ts", 2, "query A { a }", True),
        ("ui/wrapper.ts", 2, "query B { b }", True),
        ("ui/page.ts", 5, "query B { b }", False),
        ("ui/page.ts", 8, "query A { a }", False),
        ("ui/page.ts", 13, "query A { a }", False),
        ("ui/page.ts", 14, "query A { a }", True),
        ("ui/page.ts", 14, "query B { b }", True),
    ]
    assert calls[2].uri == "/graphql"
    assert calls[4].column == 11


def test_cache_policy_skip_and_conditional_execution(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/page.ts": """import {ApolloClient, gql} from '@apollo/client';
import {useQuery, useMutation, useLazyQuery, skipToken} from '@apollo/client/react';
const client = new ApolloClient({uri:'/g', defaultOptions:{watchQuery:{fetchPolicy:'cache-only'}}});
const doc = gql`query Page { title }`;
function Page() {
    useQuery(doc, {skip: true});
    useQuery(doc, skipToken);
    const {refetch: again} = useQuery(doc, {skip: true});
    again();
    useQuery(doc, {client});
    useQuery(doc, {client, fetchPolicy: 'network-only', context: {uri: '/alt'}});
    useLazyQuery(doc, {fetchPolicy: 'cache-only'});
    useMutation(gql`mutation Save { save }`, {client});
    useQuery(doc, ready ? {client} : skipToken);
    client.readQuery({query: doc});
}""",
        },
    )
    assert [(c.line, c.cache_only, c.conditional, c.uri) for c in calls] == [
        (8, False, True, ""),
        (10, True, False, "/g"),
        (11, False, False, "/alt"),
        (12, True, True, ""),
        (13, False, True, "/g"),
        (14, True, True, "/g"),
    ]


def test_explicit_client_and_ambiguous_provider_or_transport(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/page.tsx": """import {ApolloClient, HttpLink, split, gql} from '@apollo/client';
import {useQuery, ApolloProvider} from '@apollo/client/react';
const one = new ApolloClient({uri: '/one'});
const two = new ApolloClient({uri: '/two'});
const both = new ApolloClient({
    link: split(choose, new HttpLink({uri: '/a'}), new HttpLink({uri: '/b'}))
});
function Page() {
    const doc = gql`{ title }`;
    useQuery(doc);
    useQuery(doc, {client: one});
    useQuery(doc, {client: both});
    return <ApolloProvider client={one}><ApolloProvider client={two}/></ApolloProvider>;
}""",
        },
    )
    assert [c.uri for c in calls] == ["", "/one", ""]


def test_http_payloads_are_graphql_documents_and_post_requests(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "tools/run.js": """const http = require('axios');
async function launch(event) {
    const base = event.secrets.API;
    const target = `${base}/graphql`;
    function send(url) {
        const payload = {query: `mutation Enqueue { enqueue }`};
        return http.post(url, payload);
    }
    send(target);
    fetch(`${process.env.PUBLIC_URL}/graph`, {method: 'POST', body: JSON.stringify({
        operationName: 'Read', query: 'query Read { a } mutation Save { b }'
    })});
    fetch('/ignored', {method: 'GET', body: JSON.stringify({query: '{ x }'})});
    http.post('/search', {query: 'plain keyword'});
    http.post('/search', {query: runtime()});
}
function shadow(fetch) {
    fetch('/ignored', {method: 'POST', body: JSON.stringify({query: '{ x }'})});
}""",
        },
    )
    assert [(c.via, c.uri, c.uri_ref, c.kind, c.operation_name) for c in calls] == [
        ("axios.post", "/graphql", "secrets:API", "mutation", ""),
        ("fetch", "/graph", "env:PUBLIC_URL", "query", "Read"),
    ]
    assert calls[0].caller_id == symbol_node_id("repo", "tools/run.js", "launch.send")
    assert calls[0].documents[0].line == 6


def test_conditional_options_do_not_borrow_the_default_client(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/page.tsx": """import {ApolloClient, gql} from '@apollo/client';
import {useQuery, ApolloProvider, skipToken} from '@apollo/client/react';
const one = new ApolloClient({uri: '/one'});
const two = new ApolloClient({uri: '/two'});
const three = new ApolloClient({uri: '/three'});
const doc = gql`{ title }`;
function Page({ok}) {
    useQuery(doc, ok ? {client: two} : {client: three});
    useQuery(doc, ok ? {context: {uri: '/a'}} : {context: {uri: '/b'}});
    useQuery(doc, ok ? {client: three} : skipToken);
    useQuery(doc, ok ? {} : skipToken);
    useQuery(doc, dynamicOptions());
}
function Root() { return <ApolloProvider client={one}><Page/></ApolloProvider>; }""",
        },
    )
    assert [c.uri for c in calls] == ["", "", "/three", "/one", ""]
    assert all(c.conditional for c in calls)


def test_unrelated_bindings_and_dynamic_documents_remain_unresolved(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/run.ts": """import {gql, useQuery} from '@apollo/client';
import {useMutation} from 'unrelated';
const doc = gql`query Read { title }`;
function shadow(useQuery, api) {
    useQuery(doc);
    api.query({query: doc});
    useMutation(doc);
}
function run() {
    const bad = gql`query Invalid { ${fieldName} }`;
    useQuery(bad);
    useQuery(compute());
}
""",
        },
    )
    assert [(c.line, c.documents) for c in calls] == [(11, []), (12, [])]


def test_graphql_file_alias_and_option_overrides(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "tsconfig.json": '{"compilerOptions":{"paths":{"ops/*":["documents/*"]}}}',
            "documents/status.graphql": "query Status { status }",
            "ui/poll.ts": """import {useQuery, ApolloClient} from '@apollo/client';
import doc from 'ops/status.graphql';
const client = new ApolloClient({uri: '/g'});
function poll(signal) {
    const options = {client, context: { ...(signal && {fetchOptions: {signal}}) }};
    useQuery(doc, {...options});
    useQuery(doc, {client, context: ready ? {flags: true} : undefined});
    useQuery(doc, {client, ...unknown()});
}""",
        },
    )
    assert [c.uri for c in calls] == ["/g", "/g", ""]
    assert all(c.documents[0].path == "documents/status.graphql" for c in calls)


def test_axios_instance_uses_request_defaults_and_respects_overwrites(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/poll.ts": """import axios from 'axios';
const http = axios.create({baseURL: 'https://example.test/api'});
const opaque = axios.create({baseURL: 'https://example.test/other'});
opaque.post = custom;
function send() {
    const payload = {query: '{ status }'};
    http.post('/graphql', payload);
    opaque.post('/graphql', payload);
}""",
        },
    )
    assert [(c.via, c.uri) for c in calls] == [("axios.post", "https://example.test/api/graphql")]


def test_imported_axios_instance_claims_only_its_graphql_post(tmp_path: Path) -> None:
    calls = _discover(
        tmp_path,
        {
            "ui/api.ts": """import axios from 'axios';
export const books = axios.create({baseURL: 'https://books.example.test'});""",
            "ui/page.ts": """import {books as api} from './api';
function load() {
  api.post('/log', {message:'é'}); api.post('/api', {query:'query Load {title}'});
}""",
        },
    )
    assert [(c.via, c.uri) for c in calls] == [("axios.post", "https://books.example.test/api")]
    assert "ui/api.ts" in calls[0].dependencies
    (tmp_path / "axon.yaml").write_text("repo: repo\nservices: [{id: ui, roots: [ui]}]\n")
    snap, _ = index_repo(tmp_path, workers=1, use_cache=False)
    inputs = snap.link_inputs["repo"]
    assert [entry.fact.url for entry in inputs.prepared] == ["https://books.example.test/log"]
