from django.apps import AppConfig


class TrackerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tracker"

    def ready(self) -> None:
        # Imported here, not at the top: starting Citry imports the component
        # modules, which import the models, so it waits until Django's app
        # registry is ready.
        from tracker.citry_app import citry_app

        citry_app.initialize()
