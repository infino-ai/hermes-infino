# Live telemetry: OpenTelemetry logs, traces and metrics

[Back to the README](../README.md)

Logs, traces and metrics that keep arriving go through OpenSearch, not `hydrate`. Sources send OTLP to a Collector, Data Prepper writes it into OpenSearch, and Infino's OpenSearch plugin stores every index as a table on Infino. Hermes then searches those tables with the same Infino tools it uses for everything else. Exports you already have, such as past log files, load like any other company data (see [Loading data](loading-data.md)).

```mermaid
flowchart LR
  S["Your services<br/>OTLP"]
  C["OpenTelemetry Collector<br/>:4317 gRPC, :4318 HTTP"]
  D["Data Prepper<br/>one pipeline per signal"]
  O["OpenSearch<br/>with Infino's plugin"]
  I[("Infino<br/>a table per index,<br/>in Hermes's team database")]
  H["Hermes<br/>Infino tools"]
  S --> C --> D --> O --> I
  H -- search --> I
```

## 1. Run OpenSearch with Infino's plugin

Follow the Docker Compose setup in [opensearch-infino](https://github.com/infino-ai/opensearch-infino#a-docker-compose). In its `.env`, send the tables to your Infino account and to the database Hermes uses:

```
INFINO_STORAGE=cloud
INFINO_API_KEY=inf_...                       # a key that reaches the database below
INFINO_PLATFORM_URL=https://api.platform.infino.ws   # or your own install's address
INFINO_DATABASE=<Hermes's team database>
```

With `INFINO_DATABASE` set to Hermes's team database, each OpenSearch index becomes a table Hermes can already search. [Install on a cluster](https://github.com/infino-ai/opensearch-infino#install-on-a-cluster) covers installing the plugin into an OpenSearch cluster you already run.

## 2. Run the Collector and Data Prepper

[data-prepper-infino](https://github.com/infino-ai/otel/tree/data-prepper-pipeline/data-prepper-infino) is a Docker Compose stack for both, with the pipelines, retention policies and dashboards. Its README has every step. In short:

1. Start OpenSearch first. The stack joins its Docker network.
2. Create the OpenSearch user Data Prepper writes as, and put its credentials in `.env`.
3. `docker compose up -d`.
4. Send test data with `telemetrygen` and check it arrives.

Logs land in `logs-otel-v1`, spans in `otel-v1-apm-span`, and metrics in `metrics-otel-v1`, each a rollover alias over dated indices.

**Retention.** The stack deletes data after 7 days unless you change it. To search further back, set `OTEL_RETENTION_DAYS` (or `LOGS_RETENTION_DAYS`, `TRACES_RETENTION_DAYS` and `METRICS_RETENTION_DAYS`) in its `.env`, within your account's row limit. Its README shows how to size it.

## 3. Point your services at the Collector

Send OTLP to the Collector on port 4317 (gRPC) or 4318 (HTTP). Those ports accept data from anyone who can reach them, so keep them inside your network or add an authenticator to the Collector.
