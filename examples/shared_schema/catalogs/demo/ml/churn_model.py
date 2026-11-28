"""Model tasks for churn_v1: train, evaluate and predict live next to its dataset tasks in the same schema.

Evaluate and predict pin an explicit alias; nothing resolves "latest" and nothing retrains on a missing model.
Registering a run and moving the alias are deliberate steps: `bricksmith model register|promote`.
"""

from bricksmith.mlops.tasks import evaluate_task, predict_task, train_task
from bricksmith.tasks import Evaluate, Predict, Train


class ChurnTrain(Train):
    outputs = "churn_training_run"
    model = "churn_v1"
    spec = "models/churn_v1.toml"
    params = {"C": 1.0, "max_iter": 200, "random_state": 0}
    card = {
        "summary": "Synthetic logistic-regression churn classifier on tenure and spend.",
        "intended_use": "Demonstration of the model lifecycle; not for decisions about real customers.",
        "limitations": "Trained on a handful of synthetic rows; scores carry no real-world meaning.",
        "owner": "example-team",
    }

    def run(self, ctx):
        train_task(ctx, self, ctx.read("churn_training"), ctx.read("churn_provenance"), output="churn_training_run")


class ChurnEvaluate(Evaluate):
    outputs = "churn_evaluation"
    model = "churn_v1"
    spec = "models/churn_v1.toml"
    alias = "champion"

    def run(self, ctx):
        evaluate_task(ctx, self, ctx.read("churn_training"), output="churn_evaluation")


class ChurnPredict(Predict):
    outputs = "churn_scores"
    model = "churn_v1"
    spec = "models/churn_v1.toml"
    alias = "champion"

    def run(self, ctx):
        predict_task(ctx, self, ctx.read("churn_prediction"), output="churn_scores")
