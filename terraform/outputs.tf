output "artifacts_bucket" {
  description = "Bucket that release bundles are uploaded to (releases/<version>/...)."
  value       = aws_s3_bucket.artifacts.bucket
}

output "ring_thing_groups" {
  description = "Thing group ARN per rollout ring; deployments target these."
  value       = { for ring, group in aws_iot_thing_group.ring : ring => group.arn }
}

output "device_iot_policy" {
  description = "IoT policy to attach to every device certificate."
  value       = aws_iot_policy.device.name
}

output "device_role_alias" {
  description = "Role alias devices use to swap their certificate for temporary AWS credentials."
  value       = aws_iot_role_alias.device.alias
}

output "fleet_alerts_topic" {
  description = "SNS topic for fleet-level alerts."
  value       = aws_sns_topic.fleet_alerts.arn
}
