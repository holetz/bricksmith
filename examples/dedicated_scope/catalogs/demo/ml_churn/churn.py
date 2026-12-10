"""Dataset tasks of churn_v1 on model development stages (``bricksmith.mlops.stages``, decision 0040).

The development is declared from the model's own spec (key, snapshot column as the closing, exclusion rules) plus
three samples of closings. The population is the spine: every customer and snapshot flagged by the exclusion
cascade, excluded rows included. Only the training dataset drops them; the prediction dataset keeps the admitted ones.
"""

from bricksmith.mlops import dataset_spec
from bricksmith.mlops.spark import predicate_column, provenance_frame, resolve_fingerprint, validate_frame
from bricksmith.mlops.stages import parse_development
from bricksmith.tasks import ModelDataset

POPULATION_COLUMNS = ("age", "active", "spend")  # what the cascade and the segments read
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
                "definition": "the customer churns within the next closing",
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


class ChurnPopulation(ModelDataset):
    outputs = ("churn_population", "churn_exclusions")
    model = "churn_v1"
    role = "population"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415

        from bricksmith.mlops.stages.spark import apply_cascade, composition  # noqa: PLC0415

        spec, declared = dataset_spec(self), development(self)
        spine = ctx.read("ml_data.customer_features").select(
            *spec.key,
            f.to_date(f.col(spec.snapshot)).alias(spec.snapshot),
            *POPULATION_COLUMNS,
            segment(spec).alias("segment"),
        )
        population = apply_cascade(spine, declared)
        ctx.write("churn_population", population)
        ctx.write("churn_exclusions", composition(population, declared))  # per snapshot and rule


class ChurnFeatures(ModelDataset):
    outputs = "churn_features"
    model = "churn_v1"
    role = "features"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        ctx.write("churn_features", feature_frame(ctx.read("ml_data.customer_features"), dataset_spec(self)))


class ChurnLabels(ModelDataset):
    outputs = "churn_labels"
    model = "churn_v1"
    role = "labels"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415

        spec = dataset_spec(self)
        day = f.to_date(f.col(spec.snapshot))
        labels = ctx.read("ml_data.customer_features").select(
            *spec.key,
            day.alias(spec.snapshot),
            f.col(spec.label.name).cast(spec.label.type).alias(spec.label.name),
            f.date_add(day, spec.label.maturity_days).alias("label_time"),  # when the label is observable
        )
        ctx.write("churn_labels", labels)


class ChurnTraining(ModelDataset):
    outputs = ("churn_training", "churn_provenance")
    model = "churn_v1"
    role = "training"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        from bricksmith.mlops.stages.spark import build_abt  # noqa: PLC0415

        spec, declared = dataset_spec(self), development(self)
        population, labels = ctx.read("churn_population"), ctx.read("churn_labels")
        # Excluded rows are dropped here; a label that is immature, missing or repeated stops the build.
        parts = [build_abt(population, declared, name, labels=labels).data for name in ("train", "evaluation")]
        abt = parts[0].unionByName(parts[1]).withColumnRenamed("sample", "split")  # the sample is the split
        on = keys(spec)
        training = (
            abt.select(*on, "segment", "split", spec.label.name)  # the features come from their own table
            .join(ctx.read("churn_features"), on)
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
        ctx.write("churn_training", training)
        ctx.write(
            "churn_provenance", provenance_frame(ctx.io.spark, spec, "training", stamp, {"rows": training.count()})
        )


class ChurnPrediction(ModelDataset):
    outputs = "churn_prediction"
    model = "churn_v1"
    role = "prediction"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        from pyspark.sql import functions as f  # noqa: PLC0415

        from bricksmith.mlops.stages.spark import build_abt  # noqa: PLC0415

        spec, declared = dataset_spec(self), development(self)
        # Scoring keeps the excluded rows with their flags; only admitted customers are scored here.
        scoring = build_abt(ctx.read("churn_population"), declared, "live", purpose="scoring").data
        live = scoring.where(~f.col("excluded")).select(*keys(spec), "segment")
        usable = live.join(ctx.read("churn_features"), keys(spec)).where(
            f.col(spec.feature_time) <= f.col(spec.snapshot)
        )
        ctx.write(
            "churn_prediction",
            usable.select(*keys(spec), "segment", spec.feature_time, *[x.name for x in spec.features]),
        )
