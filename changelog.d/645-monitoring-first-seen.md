**Fixed**: `first_seen` of `stability_alert_response` moved each time a run saw the alert again, which made its response times too
short. A model's detail page drew measured values beside limits on another scale. Alerts that cannot be read no longer hide the
limit proposals and the lights in the portal. A cut read of the decisions or of the series index now says so. A decision is
checked against the latest one of its alert however long the history is, and of two people who decide on one alert at the same
moment the second gets `409`.
