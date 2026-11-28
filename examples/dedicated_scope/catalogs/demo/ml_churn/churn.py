from bricksmith.mlops import dataset_spec
from bricksmith.mlops.spark import (
    build_features,
    build_labels,
    build_population,
    build_prediction,
    build_training,
    latest_snapshot,
    provenance_frame,
    resolve_fingerprint,
    validate_frame,
)
from bricksmith.tasks import ModelDataset


class ChurnPopulation(ModelDataset):
    outputs = ("churn_population", "churn_exclusions")
    model = "churn_v1"
    role = "population"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        spec = dataset_spec(self)
        population, exclusions = build_population(ctx.read("ml_data.customer_features"), spec)
        ctx.write("churn_population", population)
        ctx.write("churn_exclusions", exclusions)


class ChurnFeatures(ModelDataset):
    outputs = "churn_features"
    model = "churn_v1"
    role = "features"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        ctx.write("churn_features", build_features(ctx.read("ml_data.customer_features"), dataset_spec(self)))


class ChurnLabels(ModelDataset):
    outputs = "churn_labels"
    model = "churn_v1"
    role = "labels"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        ctx.write("churn_labels", build_labels(ctx.read("ml_data.customer_features"), dataset_spec(self)))


class ChurnTraining(ModelDataset):
    outputs = ("churn_training", "churn_provenance")
    model = "churn_v1"
    role = "training"
    spec = "models/churn_v1.toml"

    def run(self, ctx):
        spec = dataset_spec(self)
        training = build_training(
            ctx.read("churn_population"), ctx.read("churn_features"), ctx.read("churn_labels"), spec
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
        spec = dataset_spec(self)
        population = ctx.read("churn_population")
        ctx.write(
            "churn_prediction",
            build_prediction(population, ctx.read("churn_features"), spec, latest_snapshot(population, spec)),
        )
