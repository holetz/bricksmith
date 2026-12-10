"""Dataset tasks of upsell_v1 on model development stages (``bricksmith.mlops.stages``, decision 0040).

The development is declared from the model's own spec (key, snapshot column as the closing, exclusion rules) plus
three samples of closings. The population is the spine: every customer and snapshot flagged by the exclusion
cascade, excluded rows included. Only the training dataset drops them; the prediction dataset keeps the admitted ones.
"""

from bricksmith.mlops import dataset_spec
from bricksmith.mlops.spark import (
    predicate_column,
    provenance_frame,
    resolve_fingerprint,
    sample_column,
    validate_frame,
)
from bricksmith.mlops.stages import parse_development
from bricksmith.tasks import ModelDataset

POPULATION_COLUMNS = ("age", "tenure_months", "plan")  # what the cascade and the segments read
SAMPLES = {
    "train": {"role": "train", "start": "2026-01-31", "end": "2026-01-31"},
    "evaluation": {"role": "out_of_time", "start": "2026-03-31", "end": "2026-03-31"},
    "live": {"role": "prediction", "start": "2026-03-31", "end": "2026-03-31"},
}


def development(task):
    """Return the development of this model: the spec's exclusions and label over closings of the snapshot column."""
    spec = dataset_spec(task)
    return parse_development(
        {
            "model": spec.model,
            "entity_keys": list(spec.key),
            "closing": spec.snapshot,
            "as_of": "2026-04-30",  # the latest closing whose performance is observed
            "samples": SAMPLES,
            "label": {
                "name": spec.label.name,
                "horizon": 1,
                "definition": "the customer upgrades within the next closing",
            },
            "exclusions": [{"name": rule.name, "where": dict(rule.where)} for rule in spec.exclusions],
        }
    )


def keys(spec):
    """Return the join columns of one observation: the entity keys and the snapshot."""
    return [*spec.key, spec.snapshot]


def segment(spec):
    """Return the Column naming the first segment a row meets, in declared order."""
    from pyspark.sql import functions as f  # noqa: PLC0415 - Spark loads only when the task runs

    return f.coalesce(*[f.when(predicate_column(rule.where), f.lit(rule.name)) for rule in spec.segments])


def feature_frame(source, spec):
    """Project the keys, the observation time and the features in contract order, cast to the declared types."""
    from pyspark.sql import functions as f  # noqa: PLC0415

    return source.select(
        *spec.key,
        f.to_date(f.col(spec.snapshot)).alias(spec.snapshot),
        f.to_date(f.col(spec.feature_time)).alias(spec.feature_time),
        *[f.col(x.name).cast(x.type).alias(x.name) for x in spec.features],
    )


class UpsellPopulation(ModelDataset):
    outputs = ("upsell_population", "upsell_exclusions")
    model = "upsell_v1"
    role = "population"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415

        from bricksmith.mlops.stages.spark import apply_cascade, composition  # noqa: PLC0415

        spec, declared = dataset_spec(self), development(self)
        # The spec's seeded key sample has no stages equivalent (decision 0040): it stays a filter on the key.
        sampled = ctx.read("customer_features").filter(sample_column(spec))
        spine = sampled.select(
            *spec.key,
            f.to_date(f.col(spec.snapshot)).alias(spec.snapshot),
            *POPULATION_COLUMNS,
            segment(spec).alias("segment"),
        )
        population = apply_cascade(spine, declared)
        ctx.write("upsell_population", population)
        ctx.write("upsell_exclusions", composition(population, declared))  # per snapshot and rule


class UpsellFeatures(ModelDataset):
    outputs = "upsell_features"
    model = "upsell_v1"
    role = "features"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        ctx.write("upsell_features", feature_frame(ctx.read("customer_features"), dataset_spec(self)))


class UpsellLabels(ModelDataset):
    outputs = "upsell_labels"
    model = "upsell_v1"
    role = "labels"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415

        spec = dataset_spec(self)
        day = f.to_date(f.col(spec.snapshot))
        labels = ctx.read("customer_features").select(
            *spec.key,
            day.alias(spec.snapshot),
            f.col(spec.label.name).cast(spec.label.type).alias(spec.label.name),
            f.date_add(day, spec.label.maturity_days).alias("label_time"),  # when the label is observable
        )
        ctx.write("upsell_labels", labels)


class UpsellTraining(ModelDataset):
    outputs = ("upsell_training", "upsell_provenance")
    model = "upsell_v1"
    role = "training"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        from bricksmith.mlops.stages.spark import build_abt  # noqa: PLC0415

        spec, declared = dataset_spec(self), development(self)
        population, labels = ctx.read("upsell_population"), ctx.read("upsell_labels")
        # Excluded rows are dropped here; a label that is immature, missing or repeated stops the build.
        parts = [build_abt(population, declared, name, labels=labels).data for name in ("train", "evaluation")]
        abt = parts[0].unionByName(parts[1]).withColumnRenamed("sample", "split")  # the sample is the split
        on = keys(spec)
        training = (
            abt.select(*on, "segment", "split", spec.label.name)  # the features come from their own table
            .join(ctx.read("upsell_features"), on)
            .join(labels.select(*on, "label_time"), on)
            .select(
                *on,
                "segment",
                spec.feature_time,
                *[x.name for x in spec.features],
                spec.label.name,
                "label_time",
                "split",
            )
        )
        validate_frame(training, spec).require()  # leaks and immature labels stop the run before any fitting
        stamp = resolve_fingerprint(ctx, spec, "training")
        ctx.write("upsell_training", training)
        ctx.write(
            "upsell_provenance", provenance_frame(ctx.io.spark, spec, "training", stamp, {"rows": training.count()})
        )


class UpsellPrediction(ModelDataset):
    outputs = "upsell_prediction"
    model = "upsell_v1"
    role = "prediction"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415

        from bricksmith.mlops.stages.spark import build_abt  # noqa: PLC0415

        spec, declared = dataset_spec(self), development(self)
        # Scoring keeps the excluded rows with their flags; only admitted customers are scored here.
        scoring = build_abt(ctx.read("upsell_population"), declared, "live", purpose="scoring").data
        live = scoring.where(~f.col("excluded")).select(*keys(spec), "segment")
        usable = live.join(ctx.read("upsell_features"), keys(spec)).where(
            f.col(spec.feature_time) <= f.col(spec.snapshot)
        )
        ctx.write(
            "upsell_prediction",
            usable.select(*keys(spec), "segment", spec.feature_time, *[x.name for x in spec.features]),
        )
