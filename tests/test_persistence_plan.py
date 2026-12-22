"""Deterministic custom repository methods for repository-only plans."""

import unittest

from kernel.extraction import persistence_plan, repository_contracts, vocabulary
from kernel.extraction.pipeline import (
    CAPABILITY_SERVICES,
    CLAUSE_INTENTIONS,
    COMPONENTS,
    DATA_MODELS,
    ERRORS,
    PERSISTENCE_PORTS,
    SERVICE_CONTRACTS,
    Pipeline,
)


MODELS = [
    {"name": "Customer", "fields": [
        {"name": "id", "type": "int", "primary_key": True},
        {"name": "email", "type": "string", "unique": True},
    ]},
    {"name": "Invoice", "fields": [
        {"name": "id", "type": "int", "primary_key": True},
        {"name": "customer_id", "type": "int", "foreign_key": {
            "target_entity": "Customer", "target_field": "id"}},
        {"name": "total_amount", "type": "decimal", "status": "deduced"},
    ]},
    {"name": "InvoiceLine", "fields": [
        {"name": "line_id", "type": "int", "primary_key": True},
        {"name": "invoice_id", "type": "int", "foreign_key": {
            "target_entity": "Invoice", "target_field": "id"}},
        {"name": "product_id", "type": "int", "foreign_key": {
            "target_entity": "Product", "target_field": "id"}},
        {"name": "quantity", "type": "int"},
        {"name": "line_total", "type": "decimal", "status": "deduced"},
    ]},
    {"name": "Product", "fields": [
        {"name": "id", "type": "int", "primary_key": True},
        {"name": "price", "type": "decimal"},
    ]},
]


class PersistencePlanTests(unittest.TestCase):
    def test_every_foreign_key_gets_a_filtered_read(self):
        planned = persistence_plan.repositories(MODELS)
        names = [method["name"] for method in planned["InvoiceLine"]]
        self.assertEqual(names, [
            "get_invoice_lines_by_invoice_id",
            "get_invoice_lines_by_product_id",
        ])
        method = planned["InvoiceLine"][1]
        self.assertEqual(method["params"],
                         [{"name": "product_id", "type": "int"}])
        self.assertEqual(method["return_type"], "list[InvoiceLine]")

    def test_clause_field_and_relation_derive_a_stable_aggregate(self):
        intentions = [{
            "clause_id": "R5", "verb": "calculate",
            "object": "invoice total", "qualifier": "from its line",
            "source": "The invoice total must be calculated from its lines.",
        }]
        planned = persistence_plan.repositories(MODELS, intentions)
        method = next(item for item in planned["InvoiceLine"]
                      if item["name"] == "calculate_total_amount")
        self.assertEqual(method["params"],
                         [{"name": "invoice_id", "type": "int"}])
        self.assertEqual(method["return_type"], "float")
        self.assertEqual(method["description"],
                         "The invoice total must be calculated from its lines.")

    def test_an_explicit_field_and_unrelated_object_derive_nothing(self):
        intentions = [
            {"verb": "reference", "object": "quantity", "qualifier": "",
             "source": "Each line references a quantity."},
            {"verb": "belong", "object": "customer", "qualifier": "",
             "source": "An invoice belongs to a customer."},
        ]
        planned = persistence_plan.repositories(MODELS, intentions)
        names = {
            method["name"]
            for methods in planned.values() for method in methods
        }
        self.assertEqual(names, {
            "get_invoices_by_customer_id",
            "get_invoice_lines_by_invoice_id",
            "get_invoice_lines_by_product_id",
        })


class _Log:
    def __init__(self):
        self.lines = []

    def write(self, message):
        self.lines.append(message)


class RepositoryOnlyPersistenceTests(unittest.TestCase):
    def test_a_repository_only_plan_skips_the_persistence_model_call(self):
        operations = ("create", "read_one", "read_all", "update", "delete")
        requirements = [
            vocabulary.CrudRequirement(model["name"], operations)
            for model in MODELS
        ]
        components = {
            "facade": {"invocation": {"commands": []}},
            "persistence": {"required": True, "technology": "sqlite"},
            "crud_services": [
                {"entity": model["name"], "operations": list(operations)}
                for model in MODELS
            ],
        }
        services = repository_contracts.complete([], MODELS, requirements, [])
        intentions = [{
            "clause_id": "R5", "verb": "calculate",
            "object": "invoice total", "qualifier": "from its line",
            "source": "The invoice total must be calculated from its lines.",
        }]
        pipe = Pipeline(llm=None, classifier=None, log=_Log())
        pipe.documents = {
            DATA_MODELS: MODELS,
            COMPONENTS: components,
            ERRORS: [],
            SERVICE_CONTRACTS: services,
            CLAUSE_INTENTIONS: intentions,
            CAPABILITY_SERVICES: {
                "services": [],
                "non_service_capabilities": [{"capability": "C1",
                                              "owner": "repository"}],
            },
        }
        pipe._generate = lambda *args, **kwargs: self.fail(
            "persistence model call must be skipped")
        pipe._step_persistence("invoice requirements")
        ports = pipe.documents[PERSISTENCE_PORTS]
        repositories = {
            repository["interface_name"]: repository
            for repository in ports["repositories"]
        }
        invoice_line = {
            method["name"]: method
            for method in repositories["InvoiceLineRepository"]["methods"]
        }
        self.assertIn("get_invoice_lines_by_product_id", invoice_line)
        self.assertIn("calculate_total_amount", invoice_line)
        self.assertEqual(invoice_line["calculate_total_amount"]["params"],
                         [{"name": "invoice_id", "type": "int"}])


if __name__ == "__main__":
    unittest.main()
