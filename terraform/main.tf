# Central systems that manage the edge fleet. Code only: validated in CI,
# not applied (see README "What is real and what is simulated").
#
#   S3 + KMS        release bundles, versioned and encrypted
#   IoT Core        one thing group per rollout ring, a least-privilege device policy
#   Credentials     devices swap their X.509 certificate for short-lived AWS
#                   credentials (role alias), so no long-lived keys live on devices
#   CloudWatch/SNS  device logs and fleet alerts

data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  iot_arn    = "arn:aws:iot:${data.aws_region.current.name}:${local.account_id}"
  thing      = "$${iot:Connection.Thing.ThingName}"
}

# ---------------------------------------------------------------- artifacts
resource "aws_kms_key" "artifacts" {
  description             = "Encrypts edge release bundles"
  enable_key_rotation     = true
  deletion_window_in_days = 14
}

resource "aws_s3_bucket" "artifacts" {
  bucket = "${var.name_prefix}-artifacts-${local.account_id}"
}

resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = aws_kms_key.artifacts.arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id

  rule {
    id     = "expire-replaced-bundles"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }
  }
}

# ---------------------------------------------------------- IoT: rings
resource "aws_iot_thing_group" "fleet" {
  name = var.name_prefix
}

resource "aws_iot_thing_group" "ring" {
  for_each = toset(var.rings)

  name              = "${var.name_prefix}-${each.key}"
  parent_group_name = aws_iot_thing_group.fleet.name
}

# ------------------------------------------------- IoT: device permissions
# A device may only connect as itself and only use its own topics and jobs.
data "aws_iam_policy_document" "device_iot" {
  statement {
    sid       = "ConnectAsSelf"
    actions   = ["iot:Connect"]
    resources = ["${local.iot_arn}:client/${local.thing}"]
  }

  statement {
    sid     = "PublishOwnTopics"
    actions = ["iot:Publish", "iot:Receive"]
    resources = [
      "${local.iot_arn}:topic/edge/${local.thing}/*",
      "${local.iot_arn}:topic/$aws/things/${local.thing}/jobs/*",
    ]
  }

  statement {
    sid     = "SubscribeOwnTopics"
    actions = ["iot:Subscribe"]
    resources = [
      "${local.iot_arn}:topicfilter/edge/${local.thing}/*",
      "${local.iot_arn}:topicfilter/$aws/things/${local.thing}/jobs/*",
    ]
  }

  statement {
    sid       = "GetTemporaryAwsCredentials"
    actions   = ["iot:AssumeRoleWithCertificate"]
    resources = [aws_iot_role_alias.device.arn]
  }
}

resource "aws_iot_policy" "device" {
  name   = "${var.name_prefix}-device"
  policy = data.aws_iam_policy_document.device_iot.json
}

# --------------------------------- short-lived AWS credentials for devices
data "aws_iam_policy_document" "credentials_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["credentials.iot.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "device" {
  name               = "${var.name_prefix}-device"
  assume_role_policy = data.aws_iam_policy_document.credentials_assume.json
}

data "aws_iam_policy_document" "device_aws" {
  statement {
    sid       = "ReadReleaseBundles"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.artifacts.arn}/releases/*"]
  }

  statement {
    sid       = "DecryptReleaseBundles"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.artifacts.arn]
  }

  statement {
    sid       = "ShipDeviceLogs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.devices.arn}:*"]
  }
}

resource "aws_iam_role_policy" "device" {
  name   = "device-least-privilege"
  role   = aws_iam_role.device.id
  policy = data.aws_iam_policy_document.device_aws.json
}

resource "aws_iot_role_alias" "device" {
  alias               = "${var.name_prefix}-device"
  role_arn            = aws_iam_role.device.arn
  credential_duration = 3600
}

# ------------------------------------------------------ logs and alerts
resource "aws_cloudwatch_log_group" "devices" {
  name              = "/${var.name_prefix}/devices"
  retention_in_days = var.log_retention_days
}

resource "aws_sns_topic" "fleet_alerts" {
  name              = "${var.name_prefix}-alerts"
  kms_master_key_id = "alias/aws/sns"
}
