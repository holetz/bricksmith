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


class UpsellPopulation(ModelDataset):
    outputs = ("upsell_population", "upsell_exclusions")
    model = "upsell_v1"
    role = "population"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        spec = dataset_spec(self)
        population, exclusions = build_population(ctx.read("customer_features"), spec)
        ctx.write("upsell_population", population)
        ctx.write("upsell_exclusions", exclusions)


class UpsellFeatures(ModelDataset):
    outputs = "upsell_features"
    model = "upsell_v1"
    role = "features"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        ctx.write("upsell_features", build_features(ctx.read("customer_features"), dataset_spec(self)))


class UpsellLabels(ModelDataset):
    outputs = "upsell_labels"
    model = "upsell_v1"
    role = "labels"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        ctx.write("upsell_labels", build_labels(ctx.read("customer_features"), dataset_spec(self)))


class UpsellTraining(ModelDataset):
    outputs = ("upsell_training", "upsell_provenance")
    model = "upsell_v1"
    role = "training"
    spec = "models/upsell_v1.toml"

    def run(self, ctx):
        spec = dataset_spec(self)
        training = build_training(
            ctx.read("upsell_population"), ctx.read("upsell_features"), ctx.read("upsell_labels"), spec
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
        spec = dataset_spec(self)
        population = ctx.read("upsell_population")
        ctx.write(
            "upsell_prediction",
            build_prediction(population, ctx.read("upsell_features"), spec, latest_snapshot(population, spec)),
        )
