import fakes
from analytics_app.ui import templates

templates.page(lambda: fakes.CATALOG, fakes.PACKAGES)