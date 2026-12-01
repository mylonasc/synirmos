# Atlas Platform Launch

## Overview

The Atlas Platform is a product owned by Northwind Analytics GmbH. It provides
shared ingestion and search for internal teams. The platform has feature
Streaming Ingest and feature Semantic Search.

Priya Nair is the product lead for the Atlas Platform. Marcus Webb is an engineer
on the ingestion team. The Atlas Platform targets analytics teams and data
engineers.

## Metrics and rollout

The Atlas Platform is measured by Weekly Active Teams and Query Latency. Weekly
Active Teams reached 420 in January 2026. Query Latency is tracked by the
observability team at Northwind Analytics GmbH.

The launch is scheduled for 15 February 2026. The Semantic Search feature uses
the Vector Index and the Reranking model. Streaming Ingest uses the Kafka Bridge.

## Architecture notes

The Atlas Platform includes a Metadata Service, a Query Router and the Vector
Index. The Metadata Service is owned by the platform team. The Query Router is
related to the Metadata Service and depends on the Vector Index.

Northwind Analytics GmbH is based in Berlin, Germany. The platform team is
located in Berlin and collaborates with the search team in Lisbon, Portugal.
