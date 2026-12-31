"""What deploy/aws/*.yaml promise, which cfn-lint doesn't look at: what the server may and may
not do, what survives an update or a deletion, and what its first start does.

It reads the templates with cfn-lint's own reader, so it runs with cfn-lint's packages and
without Django's (its name keeps Django's test runner away):

    .venv-lint/bin/python -m unittest deploy.tests.check_templates

Nothing here reaches AWS. The first start's script is run with every command that would change
this computer, or use the network, standing in.
"""

import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from cfnlint.decode import decode

AWS = Path(__file__).resolve().parent.parent / "aws"
ROOT = AWS.parent.parent
COMMIT = "0123456789abcdef0123456789abcdef01234567"
PARAMETERS = {
    "SiteAddress": "larp.example.org",
    "Commit": COMMIT,
    "AmiId": "ami-0123456789abcdef0",
    "BackupsBucketName": "made-up-backups",
    "RemovalsBucketName": "made-up-removals",
    "AWS::Region": "us-east-2",
    "AWS::AccountId": "000000000000",
    "AWS::Partition": "aws",
    "AWS::StackName": "made-up-server",
    "FirstEmail": "volunteer@example.org",
    "SecondEmail": "other-volunteer@example.org",
}
# Of the Server resource's lines, as the server that exists was made. See server-policy.json.
SERVER_AS_BUILT = "be73e6059a1158bd3562a26668777a912aa06f923a006f7705fe61baa2c66e08"
NOTHING = object()  # AWS::NoValue
BACKUPS = "arn:aws:s3:::made-up-backups"
REMOVALS = "arn:aws:s3:::made-up-removals"
PARAMETER = "arn:aws:ssm:us-east-2:000000000000:parameter/bunnyarchives/keys"
SESSION_MANAGER = [
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
]


def load(name):
    template, problems = decode(str(AWS / name))
    assert not problems, problems
    return template


def resolve(node, values, conditions):
    """A part of a template as CloudFormation would fill it in."""
    if isinstance(node, list):
        parts = (resolve(part, values, conditions) for part in node)
        return [part for part in parts if part is not NOTHING]
    if not isinstance(node, dict):
        return node
    if len(node) == 1:
        ((name, argument),) = node.items()
        if name == "Ref":
            if argument == "AWS::NoValue":
                return NOTHING
            return values.get(argument, f"<{argument}>")
        if name == "Fn::GetAtt":
            return "<%s>" % ".".join(argument if isinstance(argument, list) else [argument])
        if name == "Fn::If":
            condition, then, otherwise = argument
            chosen = then if holds(condition, values, conditions) else otherwise
            return resolve(chosen, values, conditions)
        if name == "Fn::Base64":
            return resolve(argument, values, conditions)
        if name == "Fn::Sub":
            text, extra = argument if isinstance(argument, list) else (argument, {})
            found = {**values, **{k: resolve(v, values, conditions) for k, v in extra.items()}}

            def fill(match):
                if match.group(1).startswith("!"):
                    return "${%s}" % match.group(1)[1:]
                name = match.group(1)
                if "." in name:  # an attribute of a resource
                    return f"<{name}>"
                return str(found[name])

            return re.sub(r"\$\{([^}]+)\}", fill, str(text))
    return {
        key: value
        for key, value in ((k, resolve(v, values, conditions)) for k, v in node.items())
        if value is not NOTHING
    }


def holds(name, values, conditions):
    ((kind, (left, right)),) = conditions[name].items()
    assert kind == "Fn::Equals", kind
    return resolve(left, values, conditions) == resolve(right, values, conditions)


def resources(template, practice="false"):
    values = {**PARAMETERS, "Practice": practice}
    conditions = template.get("Conditions", {})
    return {
        name: resolve(resource, values, conditions)
        for name, resource in template["Resources"].items()
    }


def as_list(value):
    return value if isinstance(value, list) else [value]


def may(statements, action, resource):
    """As IAM decides it: something must allow, and nothing may deny."""
    allowed = False
    for statement in statements:
        if any(fnmatch.fnmatchcase(action, a) for a in as_list(statement["Action"])) and any(
            fnmatch.fnmatchcase(resource, r) for r in as_list(statement["Resource"])
        ):
            if statement["Effect"] == "Deny":
                return False
            allowed = True
    return allowed


class ServerIdentityTests(unittest.TestCase):
    def setUp(self):
        self.template = load("server.yaml")

    def statements(self, practice="false"):
        role = resources(self.template, practice)["Role"]["Properties"]
        self.assertNotIn("ManagedPolicyArns", role)
        return [s for policy in role["Policies"] for s in policy["PolicyDocument"]["Statement"]]

    def may(self, action, resource, practice="false"):
        return may(self.statements(practice), action, resource)

    def test_every_allowed_action_is_named_in_full(self):
        for practice in ("true", "false"):
            for statement in self.statements(practice):
                if statement["Effect"] == "Allow":
                    for action in as_list(statement["Action"]):
                        self.assertNotIn("*", action)

    def test_it_reads_the_keys_and_no_other_parameter(self):
        for practice in ("true", "false"):
            self.assertTrue(self.may("ssm:GetParameter", PARAMETER, practice))
            other = PARAMETER.replace("/bunnyarchives/keys", "/something/else")
            for action in ("ssm:GetParameter", "ssm:GetParameters"):
                self.assertFalse(self.may(action, other, practice))
            for action in ("ssm:PutParameter", "ssm:DeleteParameter", "ssm:GetParametersByPath",
                           "ssm:DescribeParameters", "ssm:GetParameterHistory"):
                self.assertFalse(self.may(action, PARAMETER, practice), action)

    def test_it_can_be_signed_in_to_with_session_manager_and_keeps_no_log(self):
        for practice in ("true", "false"):
            for action in SESSION_MANAGER:
                self.assertTrue(self.may(action, "*", practice), action)
            for action in ("logs:PutLogEvents", "logs:CreateLogStream", "ssm:SendCommand"):
                self.assertFalse(self.may(action, "*", practice), action)

    def test_it_reads_both_buckets(self):
        for practice in ("true", "false"):
            for bucket in (BACKUPS, REMOVALS):
                self.assertTrue(self.may("s3:ListBucket", bucket, practice))
                self.assertTrue(self.may("s3:GetBucketLocation", bucket, practice))
                self.assertTrue(self.may("s3:GetObject", f"{bucket}/daily/x", practice))

    def test_the_real_server_adds_to_both(self):
        for bucket in (BACKUPS, REMOVALS):
            self.assertTrue(self.may("s3:PutObject", f"{bucket}/daily/x"))

    def test_it_deletes_only_the_backup_programs_lock_files(self):
        self.assertTrue(self.may("s3:DeleteObject", f"{BACKUPS}/daily/2026-12-30/locks/abc"))
        for resource in (f"{BACKUPS}/daily/2026-12-30/data/abc", f"{BACKUPS}/daily/locks-x",
                         f"{BACKUPS}/config", f"{REMOVALS}/2026/12/a.json",
                         f"{REMOVALS}/2026/locks/a.json"):
            self.assertFalse(self.may("s3:DeleteObject", resource), resource)

    def test_it_can_never_destroy_a_version_or_undo_a_lock(self):
        for practice in ("true", "false"):
            for action, resource in (
                ("s3:DeleteObjectVersion", f"{BACKUPS}/daily/x/locks/a"),
                ("s3:DeleteObjectVersion", f"{REMOVALS}/x"),
                ("s3:PutObjectRetention", f"{BACKUPS}/x"),
                ("s3:PutObjectLegalHold", f"{BACKUPS}/x"),
                ("s3:BypassGovernanceRetention", f"{BACKUPS}/x"),
                ("s3:DeleteBucket", BACKUPS),
                ("s3:PutBucketPolicy", BACKUPS),
                ("s3:PutBucketVersioning", REMOVALS),
                ("s3:PutLifecycleConfiguration", REMOVALS),
                ("iam:PutRolePolicy", "*"),
            ):
                self.assertFalse(self.may(action, resource, practice), action)

    def test_a_practice_server_changes_nothing(self):
        for bucket in (BACKUPS, REMOVALS):
            for action, key in (("s3:PutObject", "daily/x"), ("s3:DeleteObject", "daily/x/locks/a"),
                                ("s3:DeleteObjectVersion", "x"), ("s3:PutObjectAcl", "x")):
                self.assertFalse(self.may(action, f"{bucket}/{key}", "true"), action)
        self.assertFalse(self.may("cloudwatch:PutMetricData", "*", "true"))

    def test_a_practice_server_is_denied_outright(self):
        # So that something allowed later can't let it write by mistake.
        statements = self.statements("true") + [
            {"Effect": "Allow", "Action": "*", "Resource": "*"}
        ]
        for action in ("s3:PutObject", "s3:DeleteObject", "cloudwatch:PutMetricData"):
            self.assertFalse(may(statements, action, f"{BACKUPS}/x"), action)

    def test_the_real_server_sends_figures_under_our_name_only(self):
        (statement,) = [
            s for s in self.statements()
            if s["Effect"] == "Allow" and "cloudwatch:PutMetricData" in as_list(s["Action"])
        ]
        self.assertEqual(as_list(statement["Action"]), ["cloudwatch:PutMetricData"])
        self.assertEqual(
            statement["Condition"],
            {"StringEquals": {"cloudwatch:namespace": health_constant("NAMESPACE")}},
        )
        self.assertFalse(
            [s for s in self.statements("true")
             if s["Effect"] == "Allow" and "cloudwatch:PutMetricData" in as_list(s["Action"])]
        )

    def test_it_can_neither_silence_nor_set_off_an_alert(self):
        for practice in ("true", "false"):
            for action in (
                "cloudwatch:SetAlarmState", "cloudwatch:PutMetricAlarm",
                "cloudwatch:DeleteAlarms", "cloudwatch:DisableAlarmActions", "sns:Publish",
                "sns:Unsubscribe", "route53:UpdateHealthCheck", "route53:DeleteHealthCheck",
            ):
                self.assertFalse(self.may(action, "*", practice), action)

    def test_the_server_is_given_no_password_or_key(self):
        text = (AWS / "server.yaml").read_text()
        for forbidden in ("AWS::IAM::AccessKey", "AWS::IAM::User", "AmazonSSMManagedInstanceCore",
                          "SecretAccessKey", "KeyName"):
            self.assertNotIn(forbidden, text)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.template = load("server.yaml")

    def server(self, practice="false"):
        return resources(self.template, practice)["Server"]["Properties"]

    def test_the_server_is_as_it_was_built(self):
        text = (AWS / "server.yaml").read_text()
        server = text[text.index("\n  Server:\n") + 1 : text.index("\n  Address:\n") + 1]
        self.assertEqual(
            hashlib.sha256(server.encode()).hexdigest(),
            SERVER_AS_BUILT,
            "Something under Server changed, if only a comment. A server that exists can then "
            "not have its stack updated at all (server-policy.json).",
        )

    def test_the_names_and_addresses_are_parameters_and_nothing_is_guessed(self):
        parameters = self.template["Parameters"]
        self.assertEqual(
            set(parameters),
            {"SiteAddress", "Commit", "AmiId", "Practice", "BackupsBucketName",
             "RemovalsBucketName"},
        )
        for name, parameter in parameters.items():
            self.assertNotIn("Default", parameter, name)
            self.assertEqual(parameter["Type"], "String", name)
        self.assertEqual(list(parameters["Practice"]["AllowedValues"]), ["true", "false"])

    def test_the_parameters_refuse_what_is_not_one_of_their_kind(self):
        parameters = self.template["Parameters"]
        for name, good, bad in (
            ("SiteAddress", "larp.example.org", ("https://larp.example.org", "a b", "$(x)", "")),
            ("Commit", COMMIT, ("main", COMMIT[:12], COMMIT + "0")),
            ("AmiId", "ami-0123456789abcdef0", ("latest", "resolve:ssm:/x", "ami-")),
        ):
            pattern = parameters[name]["AllowedPattern"]
            self.assertTrue(re.fullmatch(pattern, good), name)
            for value in bad:
                self.assertFalse(re.fullmatch(pattern, value), f"{name}: {value}")

    def test_the_machine(self):
        server = self.server()
        self.assertEqual(server["ImageId"], PARAMETERS["AmiId"])
        self.assertEqual(server["InstanceType"], "t4g.medium")
        self.assertEqual(server["CreditSpecification"], {"CPUCredits": "standard"})
        self.assertEqual(server["MetadataOptions"]["HttpTokens"], "required")
        self.assertEqual(server["MetadataOptions"]["HttpPutResponseHopLimit"], 1)
        (disk,) = server["BlockDeviceMappings"]
        self.assertEqual(disk["DeviceName"], "/dev/sda1")  # Ubuntu's root disk
        self.assertEqual((disk["Ebs"]["VolumeSize"], disk["Ebs"]["Encrypted"]), (60, True))

    def test_only_the_webs_two_ports_are_open(self):
        found = resources(self.template)
        groups = [r for r in found.values() if r["Type"] == "AWS::EC2::SecurityGroup"]
        (group,) = groups
        rules = group["Properties"]["SecurityGroupIngress"]
        self.assertEqual(
            sorted((r["IpProtocol"], r["FromPort"], r["ToPort"], r["CidrIp"]) for r in rules),
            [("tcp", 80, 80, "0.0.0.0/0"), ("tcp", 443, 443, "0.0.0.0/0")],
        )
        kinds = {r["Type"] for r in found.values()}
        self.assertNotIn("AWS::EC2::SecurityGroupIngress", kinds)

    def test_the_address_is_fixed(self):
        found = resources(self.template)
        self.assertEqual(found["Address"]["Type"], "AWS::EC2::EIP")
        link = found["AddressOfServer"]["Properties"]
        self.assertEqual(link["InstanceId"], "<Server>")

    def test_a_real_server_and_its_disk_are_hard_to_destroy_and_a_practice_one_is_not(self):
        for practice, protected in (("false", True), ("true", False)):
            server = self.server(practice)
            self.assertIs(server["DisableApiTermination"], protected)
            self.assertIs(server["BlockDeviceMappings"][0]["Ebs"]["DeleteOnTermination"], not protected)
        for name in ("Server", "Address"):
            self.assertEqual(self.template["Resources"][name]["UpdateReplacePolicy"], "Retain")


def stack_policy_allows(policy, action, resource):
    allowed = False
    for statement in policy["Statement"]:
        if any(fnmatch.fnmatchcase(action, a) for a in as_list(statement["Action"])) and any(
            fnmatch.fnmatchcase(f"LogicalResourceId/{resource}", r)
            for r in as_list(statement["Resource"])
        ):
            if statement["Effect"] == "Deny":
                return False
            allowed = True
    return allowed


class StackPolicyTests(unittest.TestCase):
    def check(self, name, template, refused):
        policy = json.loads((AWS / name).read_text())
        for statement in policy["Statement"]:
            self.assertEqual(statement["Principal"], "*")
            for resource in as_list(statement["Resource"]):
                if resource != "*":
                    self.assertIn(resource.removeprefix("LogicalResourceId/"), template["Resources"])
        for resource in template["Resources"]:
            for action in ("Update:Modify", "Update:Replace", "Update:Delete"):
                expected = action not in refused.get(resource, ())
                self.assertEqual(
                    stack_policy_allows(policy, action, resource), expected, f"{action} {resource}"
                )

    def test_the_server_is_never_touched_by_an_update(self):
        every = ("Update:Modify", "Update:Replace", "Update:Delete")
        self.check(
            "server-policy.json",
            load("server.yaml"),
            {"Server": every, "Address": every, "AddressOfServer": every[1:]},
        )

    def test_the_buckets_are_never_replaced_or_removed_by_an_update(self):
        gone = ("Update:Replace", "Update:Delete")
        self.check("storage-policy.json", load("storage.yaml"), {"Backups": gone, "Removals": gone})


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.template = load("storage.yaml")
        self.found = resources(self.template)

    def test_both_are_private_encrypted_versioned_and_stay(self):
        for name, parameter in (("Backups", "made-up-backups"), ("Removals", "made-up-removals")):
            bucket = self.found[name]
            properties = bucket["Properties"]
            self.assertEqual(properties["BucketName"], parameter)
            self.assertEqual(properties["VersioningConfiguration"], {"Status": "Enabled"})
            (rule,) = properties["BucketEncryption"]["ServerSideEncryptionConfiguration"]
            self.assertEqual(rule["ServerSideEncryptionByDefault"], {"SSEAlgorithm": "AES256"})
            self.assertEqual(
                properties["PublicAccessBlockConfiguration"],
                dict.fromkeys(["BlockPublicAcls", "BlockPublicPolicy", "IgnorePublicAcls",
                               "RestrictPublicBuckets"], True),
            )
            self.assertEqual(bucket["DeletionPolicy"], "RetainExceptOnCreate")
            self.assertEqual(bucket["UpdateReplacePolicy"], "Retain")

    def test_nobody_can_remove_a_backup_for_30_days(self):
        properties = self.found["Backups"]["Properties"]
        self.assertIs(properties["ObjectLockEnabled"], True)
        self.assertEqual(
            properties["ObjectLockConfiguration"],
            {"ObjectLockEnabled": "Enabled",
             "Rule": {"DefaultRetention": {"Mode": "COMPLIANCE", "Days": 30}}},
        )

    def test_backups_expire_after_30_days_and_old_versions_a_day_later(self):
        (rule,) = self.found["Backups"]["Properties"]["LifecycleConfiguration"]["Rules"]
        self.assertEqual(rule["Status"], "Enabled")
        self.assertEqual(rule["ExpirationInDays"], 30)
        self.assertEqual(rule["NoncurrentVersionExpiration"], {"NoncurrentDays": 1})
        self.assertNotIn("Prefix", rule)

    def test_removals_are_kept_for_good(self):
        properties = self.found["Removals"]["Properties"]
        for absent in ("ObjectLockEnabled", "ObjectLockConfiguration", "LifecycleConfiguration"):
            self.assertNotIn(absent, properties)

    def refusals(self, name):
        return self.found[name]["Properties"]["PolicyDocument"]["Statement"]

    def refused(self, policy, action, key, **context):
        """Whether the bucket's policy turns the request down, whoever makes it."""
        bucket = policy.removesuffix("Policy")
        for statement in self.refusals(policy):
            self.assertEqual((statement["Effect"], statement["Principal"]), ("Deny", "*"))
            if not any(fnmatch.fnmatchcase(action, a) for a in as_list(statement["Action"])):
                continue
            resources_named = as_list(statement["Resource"])
            if not any(fnmatch.fnmatchcase(f"<{bucket}.Arn>/{key}", r) for r in resources_named):
                continue
            # Every condition must hold, as IAM decides it.
            holds_all = True
            for operator, wanted in statement.get("Condition", {}).items():
                for name, value in wanted.items():
                    given = context.get(name)
                    if operator == "Null":
                        holds_all &= (given is None) == (value == "true")
                    else:
                        self.assertEqual(operator, "Bool")
                        holds_all &= given == value
            if holds_all:
                return True
        return False

    def test_only_encrypted_connections_are_answered(self):
        for policy in ("BackupsPolicy", "RemovalsPolicy"):
            for action in ("s3:GetObject", "s3:PutObject"):
                context = {"aws:SecureTransport": "false", "s3:if-none-match": "*"}
                self.assertTrue(self.refused(policy, action, "x", **context))
            self.assertFalse(
                self.refused(policy, "s3:GetObject", "x", **{"aws:SecureTransport": "true"})
            )

    # What AWS fills in for a write: whether it makes the object (a whole upload, the last step
    # of one in parts, a copy) or is an earlier step of one in parts, and the If-None-Match header.
    MAKES = {"aws:SecureTransport": "true", "s3:ObjectCreationOperation": "true"}
    PART = {"aws:SecureTransport": "true", "s3:ObjectCreationOperation": "false"}

    def test_a_removals_entry_can_be_added_but_nobody_can_overwrite_it(self):
        entry = "2026/12/a.json"
        plain = self.refused("RemovalsPolicy", "s3:PutObject", entry, **self.MAKES)
        self.assertTrue(plain, "a write that could overwrite was let through")
        only_if_new = {**self.MAKES, "s3:if-none-match": "*"}
        self.assertFalse(self.refused("RemovalsPolicy", "s3:PutObject", entry, **only_if_new))
        # An upload in parts starts without the header, which only its last step can carry.
        self.assertFalse(self.refused("RemovalsPolicy", "s3:PutObject", entry, **self.PART))

    def test_nobody_can_delete_a_removals_entry(self):
        secure = {"aws:SecureTransport": "true"}
        for action in ("s3:DeleteObject", "s3:DeleteObjectVersion"):
            self.assertTrue(
                self.refused("RemovalsPolicy", action, "2026/12/a.json", **secure), action
            )
            # The backup program deletes its lock files, so no such refusal there.
            self.assertFalse(
                self.refused("BackupsPolicy", action, "daily/x/locks/a", **secure), action
            )
        self.assertFalse(self.refused("RemovalsPolicy", "s3:GetObject", "x", **secure))

    def test_a_failed_first_create_can_still_be_cleared_away(self):
        # AWS then deletes the policy and the empty bucket. So no refusal may name the bucket
        # itself or its policy, but the one for unencrypted connections.
        for statement in self.refusals("RemovalsPolicy"):
            if statement["Sid"] != "OnlyEncryptedConnections":
                self.assertEqual(as_list(statement["Resource"]), ["<Removals.Arn>/*"])
                for action in as_list(statement["Action"]):
                    self.assertIn(
                        action, ("s3:PutObject", "s3:DeleteObject", "s3:DeleteObjectVersion")
                    )

    def test_backups_are_written_as_before(self):
        self.assertFalse(self.refused("BackupsPolicy", "s3:PutObject", "daily/x", **self.MAKES))

    def test_the_refusal_stays_when_the_stack_is_deleted_as_the_bucket_does(self):
        policy = self.found["RemovalsPolicy"]
        self.assertEqual(policy["DeletionPolicy"], "RetainExceptOnCreate")
        self.assertEqual(policy["UpdateReplacePolicy"], "Retain")

    def test_it_can_only_be_made_in_oregon(self):
        (assertion,) = self.template["Rules"]["OnlyInOregon"]["Assertions"]
        self.assertEqual(assertion["Assert"], {"Fn::Equals": [{"Ref": "AWS::Region"}, "us-west-2"]})


def health_source():
    return (ROOT / "operations" / "health.py").read_text()


def health_constant(name):
    (value,) = re.findall(rf'^{name} = "([^"]+)"', health_source(), re.MULTILINE)
    return value


def figures_sent():
    return set(re.findall(r'^        \("(\w+)", _\w+\),$', health_source(), re.MULTILINE))


class AlertsTests(unittest.TestCase):
    # Each figure's alert: when, the figure to compare with, and which of a period's values.
    FIGURES = {
        "BackupAgeMinutes": ("GreaterThanThreshold", 90, "Maximum"),
        "CertificateDaysLeft": ("LessThanThreshold", 14, "Minimum"),
        "DiskFreePercent": ("LessThanThreshold", 15, "Minimum"),
        "RemovalsWaitingMinutes": ("GreaterThanThreshold", 15, "Maximum"),
    }

    def setUp(self):
        self.template = load("alerts.yaml")
        self.found = resources(self.template)

    def of_type(self, kind):
        return [r["Properties"] for r in self.found.values() if r["Type"] == kind]

    def alarms(self):
        return {a["AlarmName"]: a for a in self.of_type("AWS::CloudWatch::Alarm")}

    def test_the_addresses_are_parameters_and_nothing_is_guessed(self):
        parameters = self.template["Parameters"]
        self.assertEqual(set(parameters), {"SiteAddress", "FirstEmail", "SecondEmail"})
        for name, parameter in parameters.items():
            self.assertNotIn("Default", parameter, name)
            self.assertEqual(parameter["Type"], "String", name)
        for name in ("FirstEmail", "SecondEmail"):
            pattern = parameters[name]["AllowedPattern"]
            for good in ("volunteer@example.org", "a.b+site@mail.example.co"):
                self.assertTrue(re.fullmatch(pattern, good), good)
            for bad in ("", "volunteer", "a@b", "a b@example.org", "a@example.org,b@example.org"):
                self.assertFalse(re.fullmatch(pattern, bad), bad)
        server = load("server.yaml")["Parameters"]["SiteAddress"]["AllowedPattern"]
        self.assertEqual(parameters["SiteAddress"]["AllowedPattern"], server)

    def test_it_can_only_be_made_where_the_uptime_checks_are_kept(self):
        (assertion,) = self.template["Rules"]["OnlyInNorthVirginia"]["Assertions"]
        self.assertEqual(assertion["Assert"], {"Fn::Equals": [{"Ref": "AWS::Region"}, "us-east-1"]})

    def test_both_volunteers_are_emailed(self):
        self.assertEqual(len(self.of_type("AWS::SNS::Topic")), 1)
        subscriptions = self.of_type("AWS::SNS::Subscription")
        self.assertEqual(
            sorted((s["Protocol"], s["Endpoint"], s["TopicArn"]) for s in subscriptions),
            [("email", "other-volunteer@example.org", "<Topic>"),
             ("email", "volunteer@example.org", "<Topic>")],
        )

    def test_amazon_asks_the_site_whether_it_is_up(self):
        (check,) = self.of_type("AWS::Route53::HealthCheck")
        config = check["HealthCheckConfig"]
        self.assertEqual(
            {k: config[k] for k in ("Type", "FullyQualifiedDomainName", "Port", "ResourcePath")},
            {"Type": "HTTPS", "FullyQualifiedDomainName": "larp.example.org", "Port": 443,
             "ResourcePath": "/up/"},
        )
        self.assertIs(config["EnableSNI"], True)  # Caddy needs to be told which site
        self.assertEqual((config["RequestInterval"], config["FailureThreshold"]), (30, 1))

    def test_a_site_that_has_not_answered_for_3_minutes_is_told_of(self):
        alarm = self.alarms()["bunnyarchives-site-down"]
        self.assertEqual(
            (alarm["Namespace"], alarm["MetricName"], alarm["Statistic"]),
            ("AWS/Route53", "HealthCheckStatus", "Minimum"),
        )
        self.assertEqual(alarm["Dimensions"], [{"Name": "HealthCheckId", "Value": "<HealthCheck>"}])
        self.assertEqual(
            (alarm["Period"], alarm["EvaluationPeriods"], alarm["DatapointsToAlarm"]), (60, 3, 3)
        )
        self.assertEqual((alarm["ComparisonOperator"], alarm["Threshold"]),
                         ("LessThanThreshold", 1))

    def test_each_figure_that_is_sent_has_its_alert_and_no_other_has_one(self):
        ours = [a for a in self.alarms().values() if a["Namespace"] != "AWS/Route53"]
        self.assertEqual(figures_sent(), set(self.FIGURES))
        self.assertEqual(sorted(a["MetricName"] for a in ours), sorted(self.FIGURES))
        for alarm in ours:
            name = alarm["MetricName"]
            self.assertEqual(alarm["Namespace"], health_constant("NAMESPACE"), name)
            self.assertNotIn("Dimensions", alarm, name)  # the figures are sent with none
            self.assertNotIn("Unit", alarm, name)
            self.assertEqual(
                (alarm["ComparisonOperator"], alarm["Threshold"], alarm["Statistic"]),
                self.FIGURES[name],
                name,
            )
            # Three bad figures in a row, so that an update or a restart doesn't send email.
            # (Figures that stop arriving take AWS 25 to 30 minutes to act on.)
            self.assertEqual(
                (alarm["Period"], alarm["EvaluationPeriods"], alarm["DatapointsToAlarm"]),
                (300, 3, 3),
                name,
            )

    def test_no_figure_is_bad_news_and_both_the_start_and_the_end_are_told(self):
        for name, alarm in self.alarms().items():
            self.assertEqual(alarm["TreatMissingData"], "breaching", name)
            self.assertEqual(alarm["AlarmActions"], ["<Topic>"], name)
            self.assertEqual(alarm["OKActions"], ["<Topic>"], name)
            self.assertIn("docs/running/server.md", alarm["AlarmDescription"], name)
        self.assertEqual(len(self.alarms()), 5)

    def test_the_guide_names_each_alert_and_makes_the_stack_as_it_is(self):
        guide = (ROOT / "docs" / "running" / "server.md").read_text()
        for name in self.alarms():
            self.assertIn(name, guide)
        for parameter in self.template["Parameters"]:
            self.assertIn(f"ParameterKey={parameter},", guide)
        for parameter in load("server.yaml")["Parameters"]:
            # The update of a built server keeps every value.
            self.assertIn(f"ParameterKey={parameter},UsePreviousValue=true", guide)


class AlertsGuideTests(unittest.TestCase):
    """Steps in the guide that would fail a volunteer without a word if they were wrong."""

    def setUp(self):
        self.guide = (ROOT / "docs" / "running" / "server.md").read_text()

    def section(self, heading):
        """From a heading to the next one of its level or above."""
        level = heading.index(" ")
        after = self.guide.split(f"\n{heading}\n", 1)[1]
        return re.split(rf"^#{{1,{level}}} ", after, maxsplit=1, flags=re.MULTILINE)[0]

    def blocks(self, text):
        return re.findall(r"^ *```sh\n(.*?)^ *```$", text, re.MULTILINE | re.DOTALL)

    def test_the_wait_is_not_typed_along_with_the_update(self):
        # After an update that was refused, the wait says nothing for up to an hour.
        blocks = self.blocks(self.guide)
        updates = [b for b in blocks if "cloudformation update-stack" in b]
        waits = [b for b in blocks if "wait stack-update-complete" in b]
        self.assertEqual(len(updates), 2)  # the server's stack, and the alerts'
        self.assertEqual(len(waits), 2)
        for update, wait in zip(updates, waits):
            self.assertNotIn(" wait ", update)
            self.assertLess(blocks.index(update), blocks.index(wait))
            (stack,) = re.findall(r"--stack-name (\S+)", update)
            self.assertIn(f"--stack-name {stack}", wait)

    def test_the_removals_alert_is_added_without_typing_who_is_told(self):
        # A volunteer may have been put in by hand since: typing the addresses again could
        # take them off.
        section = self.section("## Add the alert for removals to alerts made before it")
        (update,) = [b for b in self.blocks(section) if "cloudformation update-stack" in b]
        self.assertIn("--stack-name bunnyarchives-alerts", update)
        self.assertIn("--region us-east-1", update)
        self.assertNotIn("ParameterValue", update)
        for parameter in load("alerts.yaml")["Parameters"]:
            self.assertIn(f"ParameterKey={parameter},UsePreviousValue=true", update)
        # The figure has to be arriving before there is an alert for it, or the alert is on.
        before = section.split("cloudformation update-stack")[0]
        for first in ("(#update-the-site)", "report_health", "RemovalsWaitingMinutes", "15 minutes"):
            self.assertIn(first, before)

    def test_each_start_in_the_clone_is_one_that_works_from_anywhere(self):
        # "cd bunnyarchives", typed inside the clone, goes into the package folder.
        for heading in ("### 10. Turn on the alerts",
                        "## Add the alerts to a server built before them",
                        "## Add the alert for removals to alerts made before it"):
            section = self.section(heading)
            self.assertNotRegex(section, r"(?m)^ *cd bunnyarchives$", heading)
            blocks = self.blocks(section)
            first = next(i for i, b in enumerate(blocks) if "file://deploy/" in b)
            self.assertTrue(
                any("cd ~/bunnyarchives" in b for b in blocks[: first + 1]), heading
            )

    def test_an_address_that_stopped_getting_alerts_can_be_put_back(self):
        section = self.section("## Who gets the alerts")
        commands = "\n".join(self.blocks(section))
        (logical,) = set(re.findall(r"--logical-resource-id (\w+)", commands))
        template = load("alerts.yaml")
        self.assertEqual(template["Resources"][logical]["Type"], "AWS::SNS::Topic")
        for command in ("sns list-subscriptions-by-topic", "sns subscribe", "--protocol email"):
            self.assertIn(command, commands)
        self.assertIn("within two days", section)

    def test_the_monthly_check_looks_at_who_is_told_and_what_is_on(self):
        section = self.section("### Once a month")
        self.assertIn("(#who-gets-the-alerts)", section)
        self.assertIn("cloudwatch describe-alarms", "\n".join(self.blocks(section)))


# What the first start would do to the machine, or fetch, standing in. $T/fail-<name> holds how
# many more times that command is to fail.
STAND_INS = r"""
T=%s
failing() {
    local left
    [[ -f $T/fail-$1 ]] || return 1
    left=$(<"$T/fail-$1")
    ((left > 0)) || return 1
    echo $((left - 1)) >"$T/fail-$1"
}
note() { echo "$*" >>"$T/calls"; }
apt-get() { note "apt-get $*"; ! failing apt-get; }
snap() {
    note "snap $*"
    [[ $1 != list || ! -e $T/no-agent ]] || return 1
    ! failing "snap-$1"
}
git() { note "git $*"; ! failing git; }
sleep() { note "sleep $*"; }
rm() { note "rm $*"; }
bash() {
    note "bash $*"
    cp "$T/etc/site.env" "$T/site.env-at-install"
    ! failing install
}
"""


class FirstStartTests(unittest.TestCase):
    def script(self, practice="false"):
        server = resources(load("server.yaml"), practice)["Server"]["Properties"]
        return server["UserData"]

    def run_it(self, practice="false", agent=True, **failures):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        t = Path(folder.name)
        if not agent:
            (t / "no-agent").touch()
        for name, times in failures.items():
            (t / f"fail-{name.replace('_', '-')}").write_text(str(times))
        script = self.script(practice)
        self.assertIn("/etc/bunnyarchives", script)
        script = script.replace("/etc/bunnyarchives", f"{t}/etc")
        first, rest = script.split("\n", 1)
        done = subprocess.run(
            ["bash", "-c", f"{STAND_INS % t}\n{rest}"], capture_output=True, text=True, timeout=60
        )
        done.calls = (t / "calls").read_text().splitlines() if (t / "calls").exists() else []
        done.folder = t
        return done

    def test_it_is_a_script_that_stops_at_a_failure_and_passes_shellcheck(self):
        for practice in ("true", "false"):
            script = self.script(practice)
            self.assertTrue(script.startswith("#!/usr/bin/env bash\n"))
            self.assertIn("\nset -euo pipefail\n", script)
            self.assertLess(len(script.encode()), 16 * 1024)  # all AWS takes
            self.assertNotIn("cloud-init status", script)  # it runs inside cloud-init
        if shutil.which("shellcheck"):
            done = subprocess.run(
                ["shellcheck", "-"], input=self.script(), capture_output=True, text=True
            )
            self.assertEqual(done.returncode, 0, done.stdout)
        else:
            self.skipTest("no shellcheck here")

    def test_it_installs_the_commit_given_with_the_settings_already_written(self):
        done = self.run_it()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        source = "/root/bunnyarchives-first"
        self.assertEqual(
            [call for call in done.calls if call.startswith(("git", "bash"))],
            [
                f"git clone --quiet https://github.com/dcltdw/bunnyarchives.git {source}",
                f"git -C {source} checkout --quiet --detach {COMMIT}",
                f"bash {source}/deploy/install.sh {COMMIT} larp.example.org",
            ],
        )
        settings = (done.folder / "site.env-at-install").read_text().splitlines()
        lines = [line for line in settings if not line.startswith("#")]
        # The buckets' names, for the backups and the list of removals: the stack can't change
        # the server afterwards. Not BUNNY_BACKUPS or BUNNY_REMOVALS, which would be used in
        # place of what the names give.
        self.assertEqual(
            lines,
            [
                "BUNNY_PRACTICE=0",
                "BUNNY_REGION=us-east-2",
                "BUNNY_BACKUPS_BUCKET=made-up-backups",
                "BUNNY_REMOVALS_BUCKET=made-up-removals",
            ],
        )
        # bunny and install.sh take the file as it is written.
        checked = subprocess.run(
            ["bash", "-c", 'source "$1"; SITE_ENV=$2; check_settings', "bash",
             str(AWS.parent / "bunny"), str(done.folder / "site.env-at-install")],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_a_practice_server_is_told_that_it_is_one_before_the_install(self):
        done = self.run_it(practice="true")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("BUNNY_PRACTICE=1\n", (done.folder / "site.env-at-install").read_text())

    def test_it_waits_out_the_machines_own_first_updates(self):
        done = self.run_it(apt_get=3, git=2, install=1)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sum(call.startswith("bash") for call in done.calls), 2)
        self.assertEqual(sum(call.startswith("sleep") for call in done.calls), 6)

    def test_it_does_not_try_for_ever(self):
        for failures, what in (({"apt_get": 999}, "apt-get"), ({"git": 999}, "git clone"),
                               ({"install": 999}, "bash")):
            with self.subTest(what):
                done = self.run_it(**failures)
                self.assertNotEqual(done.returncode, 0)
                tries = sum(call.startswith(what) for call in done.calls)
                self.assertTrue(3 <= tries <= (5 if what == "bash" else 30), tries)

    def test_session_manager_is_put_there_if_the_picture_lacks_it(self):
        with_it = self.run_it()
        self.assertFalse([c for c in with_it.calls if c.startswith("snap install")])
        without = self.run_it(agent=False)
        self.assertEqual(without.returncode, 0, without.stdout + without.stderr)
        self.assertIn("snap install amazon-ssm-agent --classic", without.calls)
        # Before the long install, so that there is a way in to see why that failed.
        self.assertLess(
            without.calls.index("snap install amazon-ssm-agent --classic"),
            next(i for i, c in enumerate(without.calls) if c.startswith("bash")),
        )

    def test_the_site_is_installed_even_if_session_manager_cannot_be(self):
        done = self.run_it(agent=False, snap_install=999)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue([c for c in done.calls if c.startswith("bash")])


if __name__ == "__main__":
    unittest.main()
