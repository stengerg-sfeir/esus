"""The extraction step prompts, each carrying an authoritative name block.

The block is produced from the previous step's output by
`kernel.extraction.vocabulary`, and the same vocabulary builds that step's
grammar, so the prompt and the grammar always agree about which names exist.
"""

import json
import os

from kernel.extraction.ordering import name_key

NAMES_HEADING = (
    "Authoritative names produced by the previous extraction step. "
    "Use only these names, copied character for character. "
    "Do not invent, abbreviate, rename or translate any of them."
)

# Putting the complete requirements in a fixed first system turn gives every
# extraction prompt the same long prefix. The backend can then reuse its KV
# cache for that prefix instead of re-prefilling 3.3k characters at every step.
# It is opt-in until it has passed the same acceptance runs as the old layout.
SHARED_CONTEXT = os.environ.get("ESUS_SHARED_CONTEXT") == "1"
SHARED_CONTEXT_SYSTEM = (
    "You are a software architect. The complete requirements are in this "
    "message. Use only facts stated here; the next message names the "
    "extraction task and the JSON shape to return."
)

# Shown to step B, the only step nothing constrains — see `intentions_block`.
# The closing warning matters as much as the list: step A's phrases name
# services, repositories and interfaces too, and B must not read those as
# entities.
INTENTIONS_HEADING = (
    "The use cases extracted from the requirements. They are the program's own "
    "words for what it does: read them for the things it keeps, and for the "
    "things it only passes through. They are NOT a data model — do not turn a "
    "use case, a service, a repository or an interface named here into an entity."
)

INTENTIONS_SYSTEM = (
    "Extract core intentions (use cases/services) from the requirements. "
    "Every intention must be grounded in words or a clause of the requirements; "
    "do not add properties, attributes, quality goals or implementation details "
    "that the requirements do not state. Keep one intention per use case and "
    "use the requirements' domain verbs and nouns consistently. "
    'Output in English as JSON: {"intentions": []}.'
)
ERRORS_SYSTEM = (
    "List the application error types the requirements need. Each entry is an exception class "
    "the program will raise: give it a class name ending in 'Error' or 'Exception' (matching the "
    "requirements when they name one), a 'base' naming the built-in it "
    "derives from, and a one-sentence 'description' saying when it is raised. "
    "When the requirements NAME a type, use that exact name — a requirement that says "
    "'CategoryNotFoundError' means a class of exactly that name, character for character. When "
    "the requirements only DESCRIBE a failure without naming it — 'error handling for missing "
    "files', 'malformed CSV', 'invalid input' — give it a clear name of your own in the same "
    "style. "
    "Use only these bases: LookupError (a value that does not exist), ValueError (a value of the "
    "wrong kind or shape), KeyError (a missing key), PermissionError, OSError (a file or the "
    "system), RuntimeError (a state the program cannot proceed from), TypeError, Exception. "
    "If the requirements look a record up by its key, a name or another identifier, register a "
    "not-found error for that entity — one per entity that is looked up — so the method that "
    "reads it has a name for the case where it is missing. This is the commonest gap: a registry "
    "holding an error for a missing order but none for a missing invoice leaves the invoice "
    "lookup naming an error that no document declares. "
    "Do not invent an error for a failure the requirements never mention, and do not turn a "
    "validation rule into an error class: a row that is malformed and skipped is not an "
    "exception unless the requirements say the program must fail on it. "
    "Give every error a scope: 'method' when a method can precondition on it (a missing entity "
    "lookup is the common case), 'global' for infrastructure failures such as database "
    "connection, file system or malformed global query, and 'unknown' when you cannot decide. "
    "A program whose requirements describe no failure at all has no errors: emit an empty list. "
    'Output strictly in English as JSON: {"errors": [{"name": "...", "base": "LookupError", '
    '"scope": "method|global|unknown", "description": "..."}]}.'
)

INVARIANTS_SYSTEM = (
    "Identify the business and data invariants explicitly stated or directly implied by the "
    "requirements. Each invariant must be a single, unique, concrete statement. Do not repeat, "
    "paraphrase or generalize the same statement. Do not invent any not grounded in the "
    "requirements. Stop as soon as all distinct statements are listed. "
    "The examples below are shapes, not facts about this program: never output "
    "an example unless the requirements state it. "
    "Give every invariant a 'kind', which is exactly one of 'schema' or 'rule'. "
    "Use 'schema' when the invariant only restates how a single field is declared — its type, "
    "whether it is nullable or optional, whether it is unique, whether it is the primary key or "
    "a foreign key, or the set of values it may take. ALL of the following are 'schema', however "
    "they are worded: a field is optional, nullable or required; a field must be a boolean, an "
    "integer, a string, a date or a timestamp; a field must be a non-null date or a non-null "
    "timestamp; a field must be a non-negative or positive integer, or must be >= 0, or must be "
    ">= 1; a field must be unique; a field is a primary key or an auto-incremented key; a field "
    "must be one of a fixed set of values; a field's value must exist in another entity, whether "
    "written as 'must reference an existing X', 'must match Y in Z' or 'must be valid (exists in "
    "X)'. A condition attached to a type, nullability or numeric bound does not change this: "
    "'reorder_threshold must be a non-negative integer if provided' is 'schema', and "
    "'price_cents must be a positive integer' is 'schema'. "
    "Use 'rule' when the invariant constrains behaviour rather than one field: it relates two "
    "different fields to each other, it makes a claim that holds only in a named state, or it "
    "bounds an aggregate or a total. Examples of 'rule': 'wine.selling_price must be strictly "
    "greater than wine.cost_price', 'the total number of bottles assigned to a StorageLocation "
    "must not exceed its max_bottle_capacity', 'loan.return_date must be null if loan.status is "
    "active', 'shipment.delivered_at must be after shipment.shipped_at', 'stock_quantity must be >= 0 when "
    "the order is confirmed', 'book.available_copies must not exceed the number of copies added "
    "for that book'. A comparison between two different fields, or a limit on a sum or a total, "
    "makes an invariant a 'rule'. A conditional clause (if/when) makes it a 'rule' ONLY when the "
    "claim itself is about another field, an aggregate, or a state named in the data model — a "
    "bare type, nullability or numeric bound stays 'schema' even when a condition is attached. "
    "The data model listed above is authoritative: an invariant must agree with it. Never call a "
    "field unique or nullable when the model declares otherwise, and never state a rule about an "
    "entity or field the model does not define — a rule about a field that is not there cannot be "
    "enforced. Where an invariant and a declared attribute would disagree, the attribute is what "
    "the model says and the invariant must not contradict it. "
    'Output strictly in English as JSON: {"invariants": [{"text": "...", "kind": "schema"}, '
    '{"text": "...", "kind": "rule"}]}.'
)

INVARIANTS_RULES_SYSTEM = (
    "Identify only the business rules the requirements state. Do not list field "
    "types, nullability, uniqueness, primary keys, foreign keys, defaults, "
    "allowed values, numeric bounds, CLI commands, repository methods or service "
    "method capabilities; those are generated mechanically from the other "
    "documents. A rule must relate two different fields, bound an aggregate or "
    "total, or state an operation's effect or failure. Return at most 10 distinct "
    "rules. Do not repeat or paraphrase the same statement. Do not invent any "
    "not grounded in the requirements. The data model listed above is "
    "authoritative: do not state a rule about an entity or field it does not "
    "define. Every invariant has kind 'rule'. The examples below are shapes, not "
    "facts about this program. "
    'Output strictly in English as JSON: {"invariants": [{"text": "...", '
    '"kind": "rule"}]}.'
)


def invariant_rules(requirements, names=None):
    return _prompt(INVARIANTS_RULES_SYSTEM, requirements, names)

DATA_MODELS_SYSTEM = (
    "Extract the data model. The FIRST field of every entity must be its primary key: set "
    "'primary_key' to true for it and false for every other field, set its 'unique' to true "
    "because a primary key is unique by definition, and never mark the primary key nullable. Set "
    "'unique' to true for every other field the requirements say must not repeat — a code, a "
    "number, an email, an ISBN or a reference that identifies one record — and false for the "
    "rest. A field a business rule calls unique is unique in the model too: the two are the same "
    "fact, and a model that says false while the rule says true contradicts itself. Use "
    "ONLY these types: 'int', 'string', 'boolean', 'decimal', 'datetime', 'date', "
    "'text', 'float'. For 'foreign_key' use null, or an object "
    '{"target_entity": "...", "target_field": "...", "relationship": "many_to_one"|"one_to_one"|'
    '"one_to_many"}. Give every field a status of "explicit" or "deduced". '
    "An entity is a thing the program KEEPS: it has a lifetime beyond one operation, because "
    "the program stores it, looks it up by an identifier, lists it, updates it, or reports "
    "totals over it. Data that is read from an input and written straight to an output is NOT "
    "an entity: a row that is parsed and re-emitted, a line that is transformed and passed on, "
    "a value that is only computed and printed — nothing stores these and nothing looks them "
    "up. If nothing in the requirements is kept, looked up or aggregated over, there is no "
    "entity to model and the correct answer is an empty list: "
    '{"data_models": []}. '
    "Never invent an entity the requirements do not name or describe: it must be possible to "
    "point at the requirements' own words for it, in whatever language they are written, and "
    "to say which stored thing those words describe. "
    "Output strictly in English as JSON."
)
COMPONENTS_SYSTEM = (
    "Classify the technology components. Facade type is one of cli, api, gui. "
    "For a cli facade you must describe the command-line surface the requirements ask for in "
    "'invocation', and then choose 'technology' to match that surface — the surface decides the "
    "technology, never the other way round. "
    "Set 'invocation' to null when the program accepts no arguments at all: a script whose whole "
    "job is to print or compute something from nothing takes nothing in, and inventing a parser "
    "for it is a defect rather than a default. "
    "Otherwise 'invocation' is an object with three lists. 'positional' holds arguments given by "
    "position, each with a name, a type and whether it is required. 'options' holds the flags a "
    "user passes; write a long option name with two dashes ('--output') and its short form with "
    "one ('-o'), and give each option a name, an optional short form, a type, whether it is "
    "required, and a default or null. 'commands' holds subcommands, each with a name, its own "
    "options, and its own 'subcommands'. "
    "A flat CLI — 'tool --opt value --opt2 value' — leaves 'commands' empty and lists its "
    "options directly. A hierarchical CLI — 'tool command --opt value', or "
    "'tool command subcommand --opt value' — names each command in 'commands' and any second "
    "level in that command's 'subcommands'. "
    "A command is the thing the program acts on — 'product', 'category' — and a subcommand is "
    "the verb it performs — 'add', 'list', 'update', 'delete'. When the requirements write "
    "'<thing> <verb>', the thing becomes a command and the verb becomes one of that command's "
    "subcommands; the verb is NEVER also an option of the command. "
    "Every command line the requirements list must appear in the surface, and each distinct "
    "thing the requirements act on is a command of its own: if they name 'book add', 'book "
    "list', 'book search', 'member add', 'member list' and 'borrow', the surface declares both "
    "'book' and 'member' as commands, and 'borrow' as a command in its own right — never as a "
    "subcommand of whichever thing was written first, and never omitted. A line whose form is "
    "'<program> <verb> --flag', with a single word between the program name and the first flag, "
    "makes that word a top-level command carrying its own options. A command that has "
    "subcommands carries no options of its own except the global ones ('-help', '-version'): "
    "the flags a verb needs ('--sku', '--name', '--id') belong to that verb's subcommand, not "
    "to the command that holds it. The same word must never appear both in a command's "
    "'options' and in that command's 'subcommands' — 'product add --sku' and 'product -add' "
    "cannot both be how a product is added. An option is a flag carrying one value, so its type "
    "is that value's shape ('str', 'int', 'bool', 'float', 'list'); 'dict' or 'object' is not "
    "an option type. Name each command once. "
    "Technology follows the surface: no arguments at all means 'none', because a plain main() "
    "needs no parser; positional arguments and no options means 'sys.argv'; any option means "
    "'argparse'; nested commands mean 'click'. If the requirements name a technology, use the "
    "name they give. If an api is requested but no technology is named, use flask; a gui "
    "without one, pyimgui. If the requirements store data but name no database, use sqlite. If "
    "the requirements store nothing at all — a program that only computes or prints, with no "
    "records to keep — then set required=false, technology=none, and leave crud_services empty; "
    "never add a database, a repository or an entity that the requirements do not ask for. "
    "external_access lists only the cloud services the requirements name. crud_services lists "
    "each bare domain entity the requirements ask to store (e.g. 'Book', 'Expense') at most "
    "once, each with a subset of "
    '["create", "read_one", "read_all", "update", "delete"]. Output strictly in English as JSON.'
)
CONTRACTS_SYSTEM = (
    "Extract high-level business service method signatures with parameters and return types. "
    "Include domain services and repository custom aggregates (e.g. "
    "get_total_by_category_and_month). Name each service exactly as the authoritative list does; "
    "a domain service name ends in 'Service' and a repository name ends in 'Repository'. "
    "Declare each method once, and give every method the parameters the requirements imply — a "
    "method that reads or writes an entity needs that entity's key and the fields it acts on. "
    "Where the operations block below names operations for an entity, the interface that owns "
    "that entity must declare a method for every one of them: a 'delete' needs a delete method "
    "that takes the entity's key, an 'update' needs an update method that takes the key and the "
    "fields it writes, and a 'create' needs a create or add method that takes the fields it "
    "writes. Do not declare an operation as supported and then omit the method that provides it. "
    "Those operations are a MINIMUM and not a maximum: having covered them, also declare the "
    "other methods the requirements imply for that entity — reading one record by its key, "
    "listing, and the custom queries, counts and aggregates the requirements describe. Do not "
    "stop at the operations list if the requirements ask for more. "
    "When the requirements describe a capability in prose rather than listing it, declare the "
    "method that provides it: 'customers should be able to search their orders and invoices' "
    "needs a search method that takes what is searched for and returns the matches, and "
    "'administrators can filter products by category' needs a filter method. A capability the "
    "CLI exposes but no method provides cannot be implemented. "
    "A state change the requirements describe needs the method that performs the transition, "
    "named for it: 'confirming an order reserves stock' needs a 'confirm_order', and "
    "'cancelling a confirmed order releases the reserved stock' needs a 'cancel_order'. A "
    "generic status setter is not a substitute — it does not say which transition it performs, "
    "so nothing the CLI names is implemented by a method of that name. "
    "Never emit a placeholder such as 'none', 'None', 'void', 'NoneType' or ':' as a parameter "
    "name or type. "
    "Where the requirements describe a failure a method can produce, name it in that method's "
    "'raises' list, copied exactly from the registered error types listed below; use an empty "
    "list for a method that raises none. Never name an error that is not registered, and never "
    "invent one here — the registry is the authoritative list. "
    "A method that creates a record cannot fail to find it: a create or an add performs no "
    "lookup, so never give a create-like method a not-found error. That error belongs to the "
    "read, update or delete method that really does look the record up. "
    "If the authoritative list is empty, or the requirements describe no domain entities at all, "
    'emit {"service_contracts": []} — never invent a service just to have something to write. '
    'Output strictly in English as JSON: {"service_contracts": [{"service_name": "...", "methods": '
    '[{"name": "...", "description": "...", "params": [{"name": "...", "type": "..."}], '
    '"return_type": "..."}]}]}.'
)

CONTRACTS_CUSTOM_SYSTEM = (
    "Extract only the CUSTOM business service methods the requirements imply: "
    "validation guards, state transitions, aggregates, reports, searches, "
    "exports and other capability methods with parameters and return types. "
    "Standard CRUD service methods are generated mechanically from the data "
    "model and must NOT be emitted here: do not write create, read, update, "
    "delete, list or get-by-id wrappers for an entity, and do not emit a "
    "service whose only methods would be those standard wrappers. Repository "
    "interfaces and their custom aggregates are also completed outside this "
    "step; emit only the custom domain methods that carry business behaviour. "
    "Name each service exactly as the authoritative list does: a domain service "
    "ends in 'Service' and a repository ends in 'Repository'. Declare each "
    "method once, and give every method the parameters the requirements imply. "
    "A state change the requirements describe needs the method that performs the "
    "transition, named for it: 'confirming an order reserves stock' needs a "
    "'confirm_order', and 'cancelling a confirmed order releases the reserved "
    "stock' needs a 'cancel_order'. A generic status setter is not a substitute. "
    "Never emit a placeholder such as 'none', 'None', 'void', 'NoneType' or ':' "
    "as a parameter name or type. Where the requirements describe a failure a "
    "method can produce, name it in that method's 'raises' list, copied exactly "
    "from the registered error types listed below; use an empty list for a "
    "method that raises none. Never name an error that is not registered, and "
    "never invent one here. A create method cannot fail to find the record it "
    "creates. If the authoritative list is empty, or the requirements describe "
    'no domain entities at all, emit {"service_contracts": []}. '
    'Output strictly in English as JSON: {"service_contracts": ['
    '{"service_name": "...", "methods": [{"name": "...", '
    '"description": "...", "params": [{"name": "...", "type": "..."}], '
    '"return_type": "..."}]}]}.'
)


def service_contracts_custom(requirements, names):
    return _prompt(CONTRACTS_CUSTOM_SYSTEM, requirements, names)

ADAPTERS_SYSTEM = (
    "Extract abstract interaction adapters mapping external input actions onto the domain service "
    "methods listed above. target_service and target_method MUST be copied exactly from that list, "
    "and target_param MUST be one of the parameters of the method you chose. When the method "
    "declares a parameter whose name is the input field's own name, map the field to THAT "
    "parameter: a field named 'category_id' goes to a parameter named 'category_id', never into "
    "an entity object beside it, because the method has already said where the value goes. "
    "Transforms: 'DIRECT', 'LOOKUP_ID', 'DECIMAL_TO_CENTS', 'ISO_DATE', 'CSV_LIST', 'ENUM_LOOKUP', 'BOOL_TO_ONE'. "
    "Choose the transform that matches the field's own name and type: 'DECIMAL_TO_CENTS' is for a "
    "money amount ('price', 'cost', 'amount', 'total', 'budget', 'limit'), never for a count, a "
    "quantity, a boolean or a description; 'CSV_LIST' is for a field that holds several values "
    "separated by commas, never for a single name, a description or a flag; 'ISO_DATE' is for a "
    "date or timestamp; 'LOOKUP_ID' is for a foreign-key identifier that must be resolved to an "
    "entity. Use 'BOOL_TO_ONE' only when a boolean presence flag supplies one for an integer threshold. Set 'lookup_entity' "
    "to an entity name when the transform is 'LOOKUP_ID', and to null for every other transform. "
    'Output strictly in English as JSON: {"interaction_adapters": [{"action_name": "...", '
    '"target_service": "...", "target_method": "...", "input_fields": [{"field_name": "...", '
    '"target_param": "...", "transform": "...", "lookup_entity": null, "required": true}]}]}.'
)
PERSISTENCE_SYSTEM = (
    "You are a software architect. Produce the persistence mappings for the entities listed above and "
    "the CUSTOM repository methods those requirements describe. "
    "Repository interfaces and their standard CRUD methods — create, read_one, read_all, update, "
    "delete — are generated mechanically, so do NOT emit those methods here. "
    "The repository list and the entity mappings are already fixed: emit one entry for each listed "
    "entity, in the order given, using exactly those entity names and, for each mapping, exactly "
    "the primary key shown. Every interface_name ends in 'Repository'. You choose the table name "
    "and, for each repository, only the additional "
    "query and aggregate methods the requirements actually describe. An empty methods list is "
    "correct when an entity has no such method. "
    "A repository holds the methods for its own entity only — never a method named after, or "
    "belonging to, any other entity in the list, and never an entity name used as a method name. "
    "Do not pad the list, and do not repeat a method you have already declared. Give each custom "
    "method a real description and return type. Declare the parameters the method's own name "
    "requires: a method that reads one record by a key, a name, an email or a date needs that "
    "key. Emit an empty params list [] only for a method that genuinely takes no argument, such "
    "as one that lists every record or reports an aggregate. Give every parameter the real name "
    "and type the requirements imply. "
    "Never emit a placeholder name or type such as 'none', 'None', 'void', 'NoneType' or ':'. "
    'Output strictly in English as JSON: {"persistence_ports": {"repositories": [{"entity": "...", '
    '"interface_name": "...", "methods": [{"name": "...", "description": "...", "params": '
    '[{"name": "...", "type": "..."}], "return_type": "..."}]}], "entity_mappings": [{"entity": '
    '"...", "table": "...", "primary_key": "...", "indexes": ["..."]}]}}.'
)


REPOSITORY_METHODS_SYSTEM = (
    "You are a software architect. Repository interfaces and their standard CRUD methods "
    "— create, read_one, read_all, update, delete — are generated mechanically from the "
    "data model. Produce only the CUSTOM query and aggregate methods the requirements "
    "describe for the listed repositories. The repository list and the entity names are "
    "fixed: emit one entry for each listed entity, in the order given, and every "
    "interface_name ends in 'Repository'. An empty methods "
    "list is correct when an entity has no custom method. Do not emit CRUD methods, do not "
    "invent a repository, do not repeat a method, and never use an entity name as a method "
    "name. Give each custom method a real description and return type. Declare the "
    "parameters the method's own name requires: a method that reads one record by a key, "
    "a name, an email or a date needs that key. Emit an empty params list [] only for a "
    "method that genuinely takes no argument. Never emit a placeholder name or type such "
    "as 'none', 'None', 'void', 'NoneType' or ':'. "
    'Output strictly in English as JSON: {"persistence_ports": {"repositories": ['
    '{"entity": "...", "interface_name": "...", "methods": [{"name": "...", '
    '"description": "...", "params": [{"name": "...", "type": "..."}], '
    '"return_type": "..."}]}]}}.'
)


def repository_methods(requirements, names):
    return _prompt(REPOSITORY_METHODS_SYSTEM, requirements, names)


def intentions(requirements):
    return _prompt(INTENTIONS_SYSTEM, requirements)


def specification_questions(clauses, requirements):
    """Ask the model to propose review questions, never to resolve them."""
    system = (
        "You review a fixed clause inventory of software requirements. "
        "Return JSON only. You do not rewrite the requirements and you do not "
        "choose an interpretation."
    )
    lines = [
        "Propose a human review question only when the answer changes the "
        "implementation, capabilities, responsibilities or services.",
        "Walk the clause list one by one. A clause can have a verb and an "
        "object and still be semantically incomplete.",
        "Use only the supplied clause ids. Never invent a clause or a "
        "requirement.",
        "",
        "For a capability, ask what the action must actually do when the "
        "requirement gives only a broad action or outcome: which operations, "
        "fields, state changes, rules, or failure behavior are required? "
        "Do not assume standard CRUD or a lifecycle that the requirements do "
        "not state.",
        "A clause such as 'manage X', 'handle X', 'support X', 'keep track of "
        "X' or 'make it easy to X' is not sufficient just because it has a "
        "verb and an object. Ask a missing question when an implementation "
        "would have to invent those details.",
        "A requirement that only lists business nouns without behavior is "
        "normally missing information, not a set of capabilities.",
        "Ask for the minimum missing decision that changes the capability "
        "graph, assignment or lifecycle. Do not ask for field lists, data "
        "types, validation details, error messages, storage schemas, SQL, UI "
        "layout, pagination, ordering, module structure, naming, or code "
        "quality: a normal implementation can choose those without changing "
        "the architecture.",
        "Do not ask a question whose answer is already stated in another "
        "clause. Combine duplicates into one question.",
        "Pay special attention to a universal constraint paired with an "
        "exception or permission: unique plus 'multiple may share the same "
        "value', always plus 'may be equal', never plus 'may', or cannot plus "
        "'enable'. If both sides are explicit, ask a contradiction question "
        "citing every conflicting clause.",
        "An explicit rule is not missing just because it leaves the detection "
        "algorithm, transaction mechanism or implementation open. Do not ask "
        "how to detect or enforce a rule that the requirements already state.",
        "Ask what business outcome or rule is required, not how to implement "
        "it. Ask at most one focused question per semantic gap; do not bundle "
        "five sub-questions into one string.",
        "",
        "Question kinds:",
        "- missing: the clause lacks information needed for a coherent design. "
        "The answer will be new information or an explicit assumption.",
        "- ambiguity: two or more grounded readings are possible and lead to "
        "different designs. Provide at least two options.",
        "- contradiction: two or more clauses cannot both hold. Cite every "
        "conflicting clause and do not decide which one wins.",
        "",
        "Do not ask about naming, style, technology choices, or details a "
        "normal implementation can choose. Do not use WordNet hypernyms to "
        "erase a specific business term.",
        "Every option source must be an exact span from the requirements, or "
        "empty. An ambiguity option must describe an interpretation, not just a "
        "synonym of another option.",
        "",
        "Clauses:",
        *(
            f"- {clause.get('id')} [{clause.get('kind')}/"
            f"{clause.get('status')}]: {clause.get('source')}"
            for clause in clauses or () if isinstance(clause, dict)
        ),
        "",
        "Requirements:",
        requirements,
        "",
        'Output strictly in English as JSON: {"spec_questions": ['
        '{"id": "Q1", "kind": "missing|ambiguity|contradiction", '
        '"clause_ids": ["R1"], "question": "...", "evidence": "...", '
        '"options": [{"id": "C1", "label": "...", '
        '"source": "exact requirements span", "impact": "..."}]}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def clause_intentions(clauses, candidate_text="", feedback=(), previous=None):
    """Normalize the fixed clause inventory, never discover or merge clauses."""
    system = (
        "You normalize a fixed inventory of specification clauses. Return JSON "
        "only. You do not add, remove, split or merge clause ids."
    )
    lines = [
        "For every actionable clause below, return at least one canonical "
        "record and use its exact `clause_id`.",
        "A clause may contain several independent actions; return several "
        "records with the same clause_id. Never merge two different clause "
        "ids into one record.",
        "Keep one noun phrase as one object: do not split a compound object "
        "into separate records for its modifier and head.",
        "Each object must be one noun phrase from the object candidates; "
        "never return a clause, a verb phrase, or several object candidates "
        "concatenated. When a clause has several actions, return one record "
        "per action with its matching object candidate.",
        "`source` must be copied exactly from that clause's source, character "
        "for character. Do not use another clause's source.",
        "`verb` and `object` must use words present in the clause source. A "
        "qualifier is optional and must also be copied from the source.",
        "Do not invent a capability, rule or object that the clause does not "
        "state. Do not assume standard CRUD or a lifecycle.",
        "The candidate block is a source vocabulary and verb/object hint, not "
        "a new requirements list.",
        "",
        "Actionable clauses:",
        *(
            f"- {clause.get('id')}: {clause.get('source')}"
            for clause in clauses or () if isinstance(clause, dict)
            and clause.get("kind") in ("capability", "constraint")
        ),
        "",
        *((("Candidates (source spans and hints):",
            candidate_text, "")
           if candidate_text else ())),
        *(("Previous invalid answer:",
           json.dumps(previous, ensure_ascii=False, sort_keys=True),
           "The previous answer was rejected:",
           *(f"- {item.get('reason')}: "
             f"{item.get('clause_id') or '?'} / "
             f"{item.get('verb')!r} / {item.get('object')!r}"
             for item in feedback or ()),
           "Fix every rejected record and return the complete set again.",
           "")
          if feedback else ()),
        'Output strictly in English as JSON: {"clause_intentions": ['
        '{"id": "I1", "clause_id": "R1", "verb": "...", "object": "...", '
        '"qualifier": "...", "source": "exact clause source"}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def canonical_intentions(requirements, intentions, feedback=(), previous=None,
                         candidate_text="", intention_ids=None):
    """Normalize prose intentions without making a planning decision."""
    system = (
        "You normalize business intentions. Return JSON only. You do not choose "
        "services, repositories, capabilities or implementation."
    )
    raw_ids = list(intention_ids or ())
    if not raw_ids:
        raw_ids = [f"A{index}" for index in range(1, len(intentions or ()) + 1)]
    lines = [
        "For every raw intention, return exactly one canonical record.",
        "The raw intentions are paraphrases and are NEVER valid sources. "
        "`source` must be copied exactly, character for character, from the "
        "REQUIREMENTS below; do not paraphrase it.",
        "`verb` and `object` must use words present in that source span. Do not "
        "add synonyms, attributes, quality goals or details. A qualifier is "
        "optional and must also be copied from the source.",
        "Do not choose an abstract verb such as prevent, allow, ensure or manage "
        "unless it literally occurs in the source. For a prohibition, use the "
        "action verb from the source and put the restriction in the qualifier.",
        "Do not merge different raw intentions. Each record's `raw_ids` must "
        "normally contain exactly one id. Only raw intentions with identical "
        "text may share a record.",
        "The object must occur in the raw intention as well as in the source. "
        "Do not generalize bookings, guests and rooms into one object.",
        "The verb must also occur in the raw intention as well as in the source; "
        "do not take a verb from a different clause or change delete/update "
        "into create.",
        "Every raw intention id must appear exactly once across all `raw_ids` "
        "lists. Do not silently drop an intention and do not reuse an id.",
        "Use the requirements' terminology; do not replace a domain word with "
        "a nearby synonym.",
        "",
        "Raw intentions:",
        *((f"{raw_id}: {text}" for raw_id, text
           in zip(raw_ids, intentions or ()))),
        "",
        "Requirements:",
        requirements,
        "",
        *((("Linguistic candidates (source spans and hints):",
            candidate_text, "")
           if candidate_text else ())),
        *(("Previous invalid answer:",
           json.dumps(previous, ensure_ascii=False, sort_keys=True),
           "The previous answer was rejected:",
           *(f"- {item.get('reason')}: "
             f"{item.get('raw') or item.get('source') or ''}"
             + (f" ({item.get('verb')!r}/{item.get('object')!r})"
                if item.get('verb') is not None or
                item.get('object') is not None else "")
             for item in feedback or ()),
           "Fix the answer and return the complete set again.",
           "")
          if feedback else ()),
        'Output strictly in English as JSON: {"canonical_intentions": ['
        '{"id": "I1", "raw_ids": ["A1"], "verb": "...", "object": "...", '
        '"qualifier": "...", "source": "exact requirements span"}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def data_models(requirements, names=None):
    return _prompt(DATA_MODELS_SYSTEM, requirements, names)


def intentions_block(intentions):
    """Step A's phrases, shown to step B — grounding, not a vocabulary.

    Step B is the only step with nothing to be constrained by. Every other step's
    grammar is generated from the names an earlier step produced, so it *cannot*
    invent one; A emits prose, which cannot become a vocabulary. B therefore ran
    on the raw requirements with an open grammar, and for a CSV-to-JSON converter
    — a program that models nothing — it filled the required shape from priors
    and invented `users, products, orders, order_items`.

    The phrases cannot close a grammar, but they can be **shown**: they are
    grounded in the requirements, so they supply the program's own words and
    remove the vacuum the priors filled. Show, don't constrain.

    Measured on the corpus, the two cases are exactly what this is for — expenses'
    phrases name **Category**, **Expense** and **Budget**; cli_tool's name a
    `main()` function, type hints and an `if __name__` guard, and nothing
    storable at all.
    """
    phrases = [
        phrase.strip()
        for phrase in (intentions or [])
        if isinstance(phrase, str) and phrase.strip()
    ]
    if not phrases:
        return None
    # Step B reads these as grounding, not as an ordered narrative.  Sorting
    # keeps the same phrases from producing a different prompt on a rerun.
    phrases.sort(key=name_key)
    listed = "\n".join(f"- {phrase}" for phrase in phrases)
    return f"{INTENTIONS_HEADING}\n{listed}"


def invariants(requirements, names=None):
    return _prompt(INVARIANTS_SYSTEM, requirements, names)


COMPONENT_PLAN_SYSTEM = (
    "You are a software architect. Return only the CLI surface PLAN for this "
    "program. The full command subtrees are generated separately; do not emit "
    "them here. "
    "The plan has these fields: "
    "facade.type is cli, api or gui; facade.technology matches that surface. "
    "facade.invocation is null ONLY when the program accepts no arguments at "
    "all. Otherwise it is an object with positional arguments, global options, "
    "and a commands list. Each command in that list has only its name; do not "
    "emit command-specific options or subcommands in this plan. "
    "If the requirements name CLI commands, invocation must not be null and the "
    "command names must be present. A command with subcommands carries no "
    "command-specific options here. "
    "persistence says whether storage is required and its technology. "
    "external_access lists only named cloud services. "
    "crud_services lists each stored entity at most once, copied from the "
    "authoritative entity list, with a subset of create, read_one, read_all, "
    "update and delete. "
    "Do not invent an entity or a database. "
    'Output strictly in English as JSON. Use null for invocation only when '
    'there are no arguments; otherwise use an object with positional, options '
    'and commands. The commands are objects containing only a name. Include '
    'persistence, external_access and crud_services.'
)


def component_plan(requirements, names, extra=None):
    return _prompt(COMPONENT_PLAN_SYSTEM, requirements, names, extra)


def component_group(requirements, group, names, extra=None):
    text = (
        f"Top-level command: `{group}`.\n"
        "Use the requirements and authoritative names below. "
        "Fill only this command's subtree."
    )
    return _prompt(text, requirements, names, extra)


def components(requirements, names, extra=None):
    return _prompt(COMPONENTS_SYSTEM, requirements, names, extra)


def errors(requirements, names=None):
    return _prompt(ERRORS_SYSTEM, requirements, names)


def components_block(vocabulary):
    """The entity names step D may use, framed as a constraint, not a mandate.

    Presenting the entity list as a plain fact ("here are the entities") reads
    as evidence that there is a domain to persist, and flips
    components.persistence.required to true. The conditional wording keeps the
    list purely a closed vocabulary.
    """
    if not vocabulary.entity_names:
        return None
    return (
        "If, and only if, the requirements ask for stored data, crud_services may use "
        "only the entity names listed here, copied exactly. If the requirements ask for "
        "no stored data, leave crud_services empty and set persistence.required=false.\n"
        f"Entities:\n{vocabulary.entity_block()}"
    )


def command_lines_block(spans):
    """The enumerated command lines step D must cover, or None when empty.

    Each span is quoted verbatim — brackets included, so `[--stock]` still
    reads as optional — preceded by how to file it: `<thing> <verb> --flag`
    becomes command `<thing>` with subcommand `<verb>` carrying those flags,
    `<program> <verb> --flag` becomes a top-level command `<verb>` carrying
    its own. Not exhaustive by design: unparseable lines stay the model's
    judgment, and the checker (which parses with the same rules) verifies.
    """
    if not spans:
        return None
    listed = "\n".join(f"{number}. `{span}`" for number, span in enumerate(spans, start=1))
    block = (
        "Each of the following command lines must appear in the surface. "
        "Go through them one by one: a line `<thing> <verb> --flag` becomes "
        "command `<thing>` with subcommand `<verb>` carrying those flags, and "
        "a line `<program> <verb> --flag` becomes a top-level command `<verb>` "
        "carrying its own flags:\n" + listed
    )
    from kernel.extraction import command_lines

    if command_lines.uses_paths(spans):
        return _filed_block(spans)
    return block


def _filed_block(spans):
    """The command lines of a prompt that nests groups, each already filed.

    A small model asked to work out the nesting from a rule flattens it
    (`category` becomes a command of its own), but it transcribes well, so
    each line is shown with the command, the subcommand path and the flags it
    becomes. Used only for such a prompt; every other prompt's block is the
    text it always was.
    """
    from kernel.extraction import command_lines

    filed = []
    for number, (span, (command, path, flags)) in enumerate(
            zip(spans, command_lines.path_attribution(spans)), start=1):
        flag_text = " ".join(f"{'--' + name if required else '[--' + name + ']'}"
                             for name, required in flags) or "no flags"
        target = (f"command `{command}`, subcommand `{path}`" if path
                  else f"command `{command}`")
        filed.append(f"{number}. `{span}` -> {target} ({flag_text})")
    return (
        "Each of the following command lines must appear in the surface, filed "
        "exactly as shown: the command, then ONE subcommand whose name is the "
        "path written after it (words separated by a single space, such as "
        "`category add`), carrying exactly those flags. Never turn a word of "
        "the path into a command of its own.\n" + "\n".join(filed)
    )


def service_contracts(requirements, names):
    return _prompt(CONTRACTS_SYSTEM, requirements, names)


def adapters(requirements, names):
    return _prompt(ADAPTERS_SYSTEM, requirements, names)


def persistence_ports(requirements, names):
    return _prompt(PERSISTENCE_SYSTEM, requirements, names)


def entity_block(vocabulary):
    """The authoritative entity list, primary key marked."""
    return f"{NAMES_HEADING}\nEntities:\n{vocabulary.entity_block()}"


def service_block(vocabulary):
    """The authoritative service list with each method's parameters."""
    return f"{NAMES_HEADING}\nServices:\n{vocabulary.service_block()}"


def _intention_lines(intentions):
    """Render canonical clause intentions as JSON when structured, else prose."""
    items = [item for item in (intentions or ()) if item is not None]
    if any(isinstance(item, dict) for item in items):
        return [
            "Canonical clause intentions (JSON objects; one per action/object):",
            json.dumps(items, ensure_ascii=False, indent=2, sort_keys=True),
        ]
    return [
        f"{index}. {text}"
        for index, text in enumerate(items, 1)
    ]


def capability_plan(intentions, commands, entities, actionable_ids=(),
                    feedback=(), previous=None):
    """Stage A: coarse business capabilities, before responsibilities/services."""
    system = (
        "You extract stable business capabilities from intentions, commands "
        "and entities. Return JSON only. Do not name a service or a repository."
    )
    ids = [str(value) for value in actionable_ids or () if str(value).strip()]
    lines = [
        "A capability is a cohesive business ability, not a method or a "
        "single CRUD action. Group related intentions/actions into one capability.",
        "Every capability and technical concern must cite one or more "
        "actionable clause ids from the intentions list below. Every "
        "actionable clause must be covered exactly once by a capability, a "
        "technical concern, or excluded_clauses. Never invent a clause id.",
        "A capability may span several entities. A validation or policy "
        "capability is valid when it is a real business decision, not merely "
        "technical input checking.",
        "",
        "Do not make plain create/read/update/delete persistence a capability. "
        "Those actions belong to the repository or the CLI adapter; put their "
        "clauses in excluded_clauses with owner repository. Use excluded_clauses "
        "with owner none/technical for non-actionable quality or context.",
        "",
        "Technical concerns are NOT capabilities. Put atomicity, database "
        "transactions, input-shape validation, persistence and error-mapping "
        "concerns in technical_concerns with the clause ids they serve; they "
        "are implemented by the transaction/CLI/error layers, not by a service.",
        "A clause whose kind is constraint must be a technical concern, never "
        "a capability and never an excluded clause. A constraint is a policy "
        "or validation rule.",
        "The intention lines below include each clause kind. Use only "
        "[capability] ids in capabilities; use [constraint] ids in "
        "technical_concerns. Never mix a constraint id into a capability.",
        "If a previous capability mixed a capability id with constraint ids, "
        "split it: keep only the capability id in capabilities and put every "
        "constraint id in technical_concerns.",
        "The only actionable clause ids are: "
        + (", ".join(ids) if ids else "(none)")
        + ". Never cite a context/quality clause id.",
        "A clause must not appear in both technical_concerns and excluded_clauses.",
        "",
        *(("Previous invalid capability plan:",
           json.dumps(previous, ensure_ascii=False, sort_keys=True),
           "It was rejected because:",
           *(f"- {item}" for item in feedback or ()),
           "Return the complete plan again, covering every actionable clause "
           "exactly once.",
           "")
          if feedback else ()),
        "",
        "Intentions:",
        *_intention_lines(intentions),
        "",
        "Commands:",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        "Entities:",
        *(f"- {entity}" for entity in entities or ()),
        "",
        'Output strictly in English as JSON: {"capability_plan": {'
        '"capabilities": [{"id": "C1", "clause_ids": ["R1", "R2"], '
        '"capability": "...", "evidence": "..."}], '
        '"technical_concerns": [{"id": "T1", "clause_ids": ["R3"], '
        '"concern": "...", '
        '"kind": "transaction|validation|error_handling|persistence|other", '
        '"evidence": "...", "handled_by": "..."}], '
        '"excluded_clauses": [{"clause_ids": ["R4"], '
        '"owner": "repository|technical|none|unknown", '
        '"reason": "..."}]}}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def capability_responsibilities(capabilities, intentions, commands, entities,
                                feedback=(), previous=None):
    """Stage B: responsibilities attached to stable capability ids."""
    system = (
        "You attach concrete responsibilities to capability ids. Return JSON "
        "only. Never invent a capability id."
    )
    lines = [
        "Each responsibility must reference exactly one capability id below.",
        "Kind is one of: business_capability, query, validation, "
        "error_handling, transaction, unknown.",
        "Every canonical clause intention below must be represented by at "
        "least one responsibility of its capability: preserve its action verb "
        "and object; do not replace, omit or generalize them.",
        "Each responsibility must cite in evidence at least one clause id "
        "from its own capability's clause_ids; use only clause ids in a JSON "
        "list such as [\"R2\"], never prose.",
        "",
        *(("Previous invalid responsibilities:",
           json.dumps(previous, ensure_ascii=False, sort_keys=True),
           "It was rejected because:",
           *(f"- {item}" for item in feedback or ()),
           "Return the complete responsibility list again, covering every "
           "capability id.",
           "")
          if feedback else ()),
        "Capabilities:",
        *(f"- {item.get('id')}"
          + (" (clauses " + ", ".join(
              str(value) for value in item.get("clause_ids") or ()) + ")"
             if item.get("clause_ids") else "")
          + f": {item.get('capability')}"
          for item in capabilities or () if isinstance(item, dict)),
        "",
        "Intentions:",
        *_intention_lines(intentions),
        "",
        "Commands:",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        "Entities:",
        *(f"- {entity}" for entity in entities or ()),
        "",
        'Output strictly in English as JSON: {"responsibilities": ['
        '{"id": "R1", "capability": "C1", "responsibility": "...", '
        '"kind": "...", "evidence": ["R2"]}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def capability_services(capabilities, responsibilities, repositories, entities,
                        commands, explicit_names=(), feedback=(), previous=None):
    """Stage C: choose the service set first, then assign capabilities."""
    explicit = tuple(name for name in explicit_names or () if name)
    capability_ids = [
        item.get("id") for item in capabilities or ()
        if isinstance(item, dict) and item.get("id")
    ]
    explicit_line = (
        ["The intentions explicitly name these services: "
         + ", ".join(explicit)
         + ". When one of them is the cohesive boundary for these "
           "capabilities, use that exact name instead of inventing a "
           "parallel service."]
        if explicit else []
    )
    system = (
        "You choose a minimal set of cohesive services, then assign every "
        "capability to one service or to a non-service owner. Return JSON only. "
        "Never invent a capability id."
    )
    lines = [
        "First choose the smallest set of cohesive services. Several "
        "capabilities should share one service when they belong to the same "
        "lifecycle or business boundary; do not create one service per capability.",
        "A service must own at least one non-CRUD responsibility. Do not create "
        "<Entity>Service merely to mirror repository create/read/update/delete; "
        "those capabilities belong to non_service_capabilities with owner "
        "repository.",
        "Then assign every capability exactly once, either to a service or to "
        "non_service_capabilities with owner repository, none or unknown.",
        "The only valid capability ids are: "
        + (", ".join(capability_ids) if capability_ids else "(none)")
        + ". Never emit any other id.",
        "",
        *(("Previous invalid service plan:",
           json.dumps(previous, ensure_ascii=False, sort_keys=True),
           "It was rejected because:",
           *(f"- {item}" for item in feedback or ()),
           "Return the complete plan again, assigning every valid capability "
           "exactly once.",
           "")
          if feedback else ()),
        "",
        "A service may have several root entities and must give a non-empty "
        "root_entities list and a rationale. Do not force <Entity>Service names. "
        "Validation/transaction capabilities may be services when they carry a "
        "real business policy; technical concerns should be none/repository.",
        "A service needs at least one capability. A non-service owner cannot "
        "also belong to a service.",
        "",
        *explicit_line,
        "",
        "Capabilities:",
        *(f"- {item.get('id')}: {item.get('capability')}"
          for item in capabilities or () if isinstance(item, dict)),
        "",
        "Responsibilities:",
        *(f"- {item.get('id')} ({item.get('capability')}, {item.get('kind')}): "
          f"{item.get('responsibility')}"
          for item in responsibilities or () if isinstance(item, dict)),
        "",
        "Repositories and methods:",
        *(f"- {repo}" for repo in repositories or ()),
        "",
        "Entities:",
        *(f"- {entity}" for entity in entities or ()),
        "",
        "Commands:",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        'Output strictly in English as JSON: {"capability_services": {'
        '"services": [{"service_name": "OrderService", '
        '"root_entities": ["Order"], "rationale": "...", '
        '"capabilities": ["C1", "C2"]}], '
        '"non_service_capabilities": [{"capability": "C3", '
        '"owner": "repository|none|unknown", "rationale": "..."}]}}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def capability_decisions(capabilities, responsibilities, repositories, entities,
                         commands):
    """Stage C: one owner per capability, grouped into minimal services."""
    system = (
        "You choose the implementation owner of each capability and group "
        "capabilities into cohesive services. Return JSON only. Never invent "
        "a capability id."
    )
    lines = [
        "For each capability, choose exactly one owner:",
        '- "repository": one repository operation/query fully implements it.',
        '- "service": it is a cohesive domain capability needing decisions, '
        "state, coordination, or a business policy. It may validate, span "
        "several entities, or orchestrate several repositories.",
        '- "none": a purely technical concern already enforced elsewhere.',
        '- "unknown": you cannot decide safely.',
        "",
        "Use the smallest number of cohesive services. Several capabilities "
        "may share one service when they have the same lifecycle/business "
        "boundary; do not create one service per capability. Do not force "
        "<Entity>Service names. A service may have several root entities. "
        "Validation/transaction capabilities may be services when they carry "
        "a real business policy. A service decision needs a service_name "
        "ending in Service, a non-empty root_entities list and a rationale. "
        "Return every capability id exactly once.",
        "",
        "Capabilities:",
        *(f"- {item.get('id')}: {item.get('capability')}"
          for item in capabilities or () if isinstance(item, dict)),
        "",
        "Responsibilities:",
        *(f"- {item.get('id')} ({item.get('capability')}, {item.get('kind')}): "
          f"{item.get('responsibility')}"
          for item in responsibilities or () if isinstance(item, dict)),
        "",
        "Repositories and methods:",
        *(f"- {repo}" for repo in repositories or ()),
        "",
        "Entities:",
        *(f"- {entity}" for entity in entities or ()),
        "",
        "Commands:",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        'Output strictly in English as JSON: {"service_decisions": ['
        '{"capability": "C1", "owner": "repository|service|none|unknown", '
        '"service_name": null, "root_entities": [], "rationale": "", '
        '"evidence": "..."}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def responsibility_plan(intentions, commands, entities):
    """Stage 1: responsibilities, before any service name is chosen."""
    system = (
        "You extract the business responsibilities implied by the intentions, "
        "commands and entities. Return JSON only. Do not name a service here."
    )
    lines = [
        "Intentions:",
        *(f"{index}. {text}" for index, text in enumerate(intentions or (), 1)),
        "",
        "Commands:",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        "Entities:",
        *(f"- {entity}" for entity in entities or ()),
        "",
        "Return every responsibility once, with an id and its evidence.",
        "Kind is one of: business_capability, query, validation, "
        "error_handling, transaction, unknown.",
        "",
        'Output strictly in English as JSON: {"responsibilities": ['
        '{"id": "R1", "responsibility": "...", "kind": "...", '
        '"evidence": "..."}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def _chat_prompt(system, user):
    return (
        f"<|im_start|>system\n{system}<|im_end|>\n"
        f"<|im_start|>user\n{user}<|im_end|>\n"
        "<|im_start|>assistant\n"
    )


def service_decisions(responsibilities, repositories, entities, commands):
    """Stage 2: decide the owner of each responsibility."""
    system = (
        "You classify each responsibility as repository, service, none or "
        "unknown. Return JSON only. Never invent a responsibility id."
    )
    lines = [
        "For each responsibility, choose exactly one owner:",
        '- "repository": one repository operation, query, filter, report or '
        "aggregate fully implements it.",
        '- "service": it is a cohesive domain capability that needs decisions, '
        "state, coordination, or a business policy. It may validate, enforce "
        "consistency, span several entities, or orchestrate several repositories.",
        '- "none": a purely technical concern already enforced elsewhere, with '
        "no domain decision.",
        '- "unknown": you cannot decide safely.',
        "",
        "A validation or transaction responsibility may be a service when it "
        "carries a real business policy; do not decide from the category name. "
        "A service may have several root entities and a name of your choice "
        "ending in Service; do not force an EntityService name or one service "
        "per entity. Keep the set of services minimal and cohesive.",
        "For owner=service, give a non-empty service_name, a non-empty "
        "root_entities list using entity names above, and a rationale. For the "
        "other owners, service_name may be null, root_entities may be empty and "
        "rationale may be empty. Return every responsibility id exactly once.",
        "",
        "Responsibilities:",
        *(f"- {item.get('id')}: {item.get('responsibility')} "
          f"(kind={item.get('kind')})"
          for item in responsibilities or () if isinstance(item, dict)),
        "",
        "Repositories and methods:",
        *(f"- {repo}" for repo in repositories or ()),
        "",
        "Entities:",
        *(f"- {entity}" for entity in entities or ()),
        "",
        "Commands:",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        'Output strictly in English as JSON: {"service_decisions": ['
        '{"responsibility": "R1", "owner": "repository|service|none|unknown", '
        '"service_name": null, "root_entities": [], "rationale": "", '
        '"evidence": "..."}]}.',
    ]
    return _chat_prompt(system, "\n".join(lines))


def service_plan(mechanical_names, intentions, commands=()):
    """A small business-service plan before the full contracts document.

    The mechanical names are repositories only. The command leaves are shown
    for coverage, not as a naming rule: a command tells us a capability must
    exist, but its first word is not promoted to a service. The model must
    either name a business capability and copy its responsibility from an
    intention/command, or say `unknown`; the caller drops unknown services.
    """
    lines = [
        "Choose the custom business services implied by these intentions and "
        "commands.",
        "",
        "Already-generated mechanical interfaces (do not list them, and do "
        "not propose a service that only wraps them):",
        *(f"- {name}" for name in mechanical_names or ()),
        "",
        "Intentions:",
        *(f"{index}. {text}" for index, text in enumerate(intentions or (), 1)),
        "",
        "Commands to cover (context only; do not turn a command word into a "
        "service name):",
        *(f"- {leaf}" for leaf in commands or ()),
        "",
        "Rules:",
        "- List only services that own a real business capability.",
        "- A repository already owns CRUD, simple queries, filters, reports "
        "and aggregates on one entity; do not create a service for those "
        "commands.",
        "- A command that no repository can serve still needs a service; do "
        "not leave it uncovered just because it is not an intention.",
        "- Do not list validation, error-handling, transaction, status, state, "
        "configuration or logging helpers.",
        "- Do not list a repository.",
        "- For every service, copy the intention or command phrase that states "
        "its responsibility into 'responsibility'; if the responsibility is "
        "not a business capability, write 'unknown'.",
        "- One service per capability. An empty list is valid when the "
        "repositories and their queries cover all intentions and commands.",
        "",
        'Output strictly in English as JSON: {"service_plan": ['
        '{"service_name": "...Service", "responsibility": "..."}]}.',
    ]
    return "\n".join(lines)


def service_plan_block(names, evidence=()):
    """The closed service set for step E, when one was derived.

    The grammar closes `service_name` to the same names. The prompt repeats
    them with the command/entity evidence because a model that only sees
    alternatives in the grammar still needs to know which non-CRUD command a
    service owns (`product restock` needs a method on `ProductService`).
    """
    names = [name for name in (names or ()) if name]
    if not names:
        return ""
    reasons = dict(evidence or ())
    lines = [
        "Allowed service names (use exactly these names, once each, and no "
        "other service):"
    ]
    for name in names:
        reason = reasons.get(name)
        lines.append(f"- {name}" + (f" — {reason}" if reason else ""))
    return "\n".join(lines)


def combined_block(vocabulary):
    """Entities and services, for a step that needs both (step G)."""
    sections = []
    if vocabulary.service_block():
        sections.append(f"Services:\n{vocabulary.service_block()}")
    if vocabulary.entity_block():
        sections.append(f"Entities:\n{vocabulary.entity_block()}")
    return f"{NAMES_HEADING}\n" + "\n".join(sections)


def requirements_block(vocabulary, operations=True):
    """The entities step B produced and, optionally, the required operations.

    Steps E and H both own method sets — E for the repositories it declares, H
    for the rest — and neither was ever told which operations an entity is
    supposed to support. `components` said a `Category` supports a `delete`;
    nothing carried that to the step writing the methods, so no repository in
    inventory or library ever had one.
    """
    sections = []
    if vocabulary.entity_block():
        sections.append(f"Entities:\n{vocabulary.entity_block()}")
    if operations and vocabulary.operations_block():
        sections.append(f"Required operations:\n{vocabulary.operations_block()}")
    if vocabulary.errors_block():
        sections.append(f"Registered error types:\n{vocabulary.errors_block()}")
    if not sections:
        return None
    return f"{NAMES_HEADING}\n" + "\n".join(sections)


def _prompt(system, requirements, names=None, extra=None):
    names_section = f"\n\n{names}\n" if names else "\n"
    if extra:
        names_section += f"\n{extra}\n"
    if SHARED_CONTEXT:
        return (
            f"<|im_start|>system\n{SHARED_CONTEXT_SYSTEM}\n"
            f"{requirements}<|im_end|>\n"
            f"<|im_start|>user\n{system}{names_section}<|im_end|>\n"
            "<|im_start|>assistant\n"
        )
    return (
        f"<|im_start|>system\n{system}{names_section}<|im_end|>\n"
        f"<|im_start|>user\n{requirements}<|im_end|>\n<|im_start|>assistant\n"
    )
