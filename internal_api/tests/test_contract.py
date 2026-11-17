"""Contract tests: the JSON the V3 app reads matches /internal/schema/.

Each endpoint is called for real and its response is validated against the
OpenAPI document (openapi.py), which pins the shapes the app's mock Django and
djangoMap.js expect. A field renamed, dropped or retyped here fails this,
before it fails the app. The validator covers the JSON Schema the document
uses (type, required, properties, additionalProperties: false, items, enum,
$ref); it is deliberately small so no dependency is needed.
"""

import re

from django.core.cache import cache
from django.urls import URLPattern, URLResolver, get_resolver

from internal_api import openapi
from sales_app.models import Household, HouseholdMember

from .helpers import (
    REP_PASSWORD,
    InternalApiTestCase,
    current_code,
    make_fin,
    make_rep,
    make_user,
)

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


def _is_type(value, name):
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


def validate(value, schema, path="$"):
    """[error, ...] for ``value`` against ``schema``; empty when it conforms."""
    if "$ref" in schema:
        schema = openapi.SCHEMAS[schema["$ref"].rsplit("/", 1)[1]]
    errors = []
    types = schema.get("type")
    if types is not None:
        types = types if isinstance(types, list) else [types]
        if not any(_is_type(value, t) for t in types):
            return [f"{path}: {type(value).__name__} is not {types}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing {key}")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            errors += [f"{path}: unexpected {k}" for k in value if k not in props]
        for key, sub in props.items():
            if key in value:
                errors += validate(value[key], sub, f"{path}.{key}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors += validate(item, schema["items"], f"{path}[{i}]")
    return errors


def _routes(resolver, prefix=""):
    for entry in resolver.url_patterns:
        pattern = prefix + str(entry.pattern)
        if isinstance(entry, URLResolver):
            yield from _routes(entry, pattern)
        elif isinstance(entry, URLPattern):
            yield pattern


class ContractTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.rep = make_rep("rep.contract")
        self.signed_in = self.client.post(
            "/internal/token",
            data={
                "username": self.rep.username,
                "password": REP_PASSWORD,
                "otp": current_code(self.rep),
            },
            content_type="application/json",
        )
        self.token = self.signed_in.json()["token"]
        self.rep_auth = {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}
        self.user = make_user("Lee", "Vance", fico=705, birth_date="198001")
        make_fin(
            self.user, level=1, new_term_with_goodloan=360, purchase_date="02/03/2012"
        )
        self.spouse = make_user("Mia", "Vance", fico=698)
        make_fin(self.spouse, level=1, mortgage_overall_balance=0)
        household = Household.objects.create()
        for user, role in ((self.user, "primary"), (self.spouse, "spouse")):
            HouseholdMember.objects.create(
                household=household,
                user_id=user.user_id,
                role=role,
                link_source="manual",
            )
        self.alone = make_user("Ned", "Yu")
        make_fin(self.alone, level=2, new_term_with_goodloan=360)

    def assertConforms(self, response, path, method):
        self.assertEqual(
            response.status_code, 200, (path, method, response.content[:300])
        )
        schema = {"$ref": f"#/components/schemas/{openapi.RESPONSES[(path, method)]}"}
        errors = validate(response.json(), schema)
        self.assertEqual(errors, [], (path, method))

    def assertError(self, response, status):
        self.assertEqual(response.status_code, status)
        self.assertEqual(validate(response.json(), openapi.ERROR), [])

    def test_every_endpoint_returns_its_documented_shape(self):
        ids = f"{self.user.user_id},{self.alone.user_id},999999"
        self.assertConforms(self.signed_in, "/internal/token", "post")
        self.assertConforms(
            self.send("post", "/internal/token/refresh/", {}, self.rep_auth),
            "/internal/token/refresh/",
            "post",
        )
        self.assertConforms(
            self.get("/internal/me/", self.rep_auth), "/internal/me/", "get"
        )
        for auth in (self.rep_auth, self.service_headers()):
            self.assertConforms(
                self.get(f"/internal/clients/?ids={ids}", auth),
                "/internal/clients/",
                "get",
            )
            for user in (self.user, self.alone):
                self.assertConforms(
                    self.get(f"/internal/clients/{user.user_id}/", auth),
                    "/internal/clients/{user_id}/",
                    "get",
                )
                response = self.get(
                    f"/internal/clients/{user.user_id}/calculated/", auth
                )
                self.assertConforms(
                    response, "/internal/clients/{user_id}/calculated/", "get"
                )
            self.assertConforms(
                self.send(
                    "post",
                    "/internal/pricing/rate/",
                    {
                        "portalUserId": self.user.user_id,
                        "loanAmount": 350000,
                        "ltv": 0.85,
                        "fico": 650,
                    },
                    auth,
                ),
                "/internal/pricing/rate/",
                "post",
            )
        self.assertConforms(
            self.send(
                "patch",
                f"/internal/clients/{self.alone.user_id}/",
                {"user": {"city": "CARY"}, "financialStatus": {"lender": "UWM"}},
                self.rep_auth,
            ),
            "/internal/clients/{user_id}/",
            "patch",
        )

    def test_both_calculated_scopes_are_covered(self):
        linked = self.get(
            f"/internal/clients/{self.user.user_id}/calculated/", self.rep_auth
        ).json()
        alone = self.get(
            f"/internal/clients/{self.alone.user_id}/calculated/", self.rep_auth
        ).json()
        self.assertEqual((linked["scope"], alone["scope"]), ("household", "client"))
        self.assertEqual(
            validate(linked["ownFile"], openapi.CALCULATED["properties"]["ownFile"]), []
        )

    def test_errors_are_documented_errors(self):
        self.assertError(self.get("/internal/clients/", self.service_headers()), 400)
        self.assertError(
            self.get("/internal/me/", {"HTTP_AUTHORIZATION": "Bearer glr_x"}), 401
        )
        self.assertError(self.get("/internal/clients/?ids=1", {}), 403)
        self.assertError(
            self.get("/internal/clients/999999/", self.service_headers()), 404
        )

    def test_every_route_is_documented_and_every_documented_path_is_routed(self):
        routed = {
            "/" + re.sub(r"<(?:int|uuid):(\w+)>", r"{\1}", p)
            for p in _routes(get_resolver())
            if p.startswith("internal/") and "dashboard" not in p
            # sales_app.routing_api (BR-1..12): its own caller token, not this app.
            and not p.startswith("internal/routing/")
            # sales_app.master_mismo: the ARIVE export's MISMO_EXPORT token, not this app.
            and not p.endswith("/master-mismo/")
        }
        documented = set(openapi.document()["paths"])
        self.assertEqual(routed - {"/internal/token/"}, documented)
        for path, _method in openapi.RESPONSES:
            self.assertIn(path, documented)

    def test_the_served_schema_is_the_document(self):
        self.assertEqual(self.get("/internal/schema/", {}).json(), openapi.document())
