# Databricks notebook source
# Synthetic stand-in for a publishing step: it only prints which report it received.
report = dbutils.widgets.get("report")  # noqa: F821 - provided by the Databricks notebook runtime
print(f"published {report}")  # noqa: T201
