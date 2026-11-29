from bricksmith.quality import Check, require_check
from bricksmith.tasks import Task


class CheckCustomerFeatures(Task):
    """Gate: every feature row has a customer."""

    def run(self, ctx):
        require_check(Check.not_null("customer_id"), ctx.read("customer_features"))
