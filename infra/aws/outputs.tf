output "alb_dns_name" {
  description = "CNAME your domain_name to this."
  value       = aws_lb.main.dns_name
}

output "app_url" {
  value = "${var.certificate_arn != "" ? "https" : "http"}://${var.domain_name}"
}

output "ecs_cluster" {
  value = aws_ecs_cluster.main.name
}

output "ecs_service" {
  value = aws_ecs_service.app.name
}

output "migrate_command" {
  description = "Run migrations as a one-off Fargate task (CD would run this before updating the service)."
  value = join(" ", [
    "aws ecs run-task --cluster ${aws_ecs_cluster.main.name} --launch-type FARGATE",
    "--task-definition ${aws_ecs_task_definition.app.family}",
    "--network-configuration 'awsvpcConfiguration={subnets=[${join(",", aws_subnet.public[*].id)}],securityGroups=[${aws_security_group.app.id}],assignPublicIp=ENABLED}'",
    "--overrides '{\"containerOverrides\":[{\"name\":\"app\",\"command\":[\"alembic\",\"upgrade\",\"head\"]}]}'",
  ])
}

output "admin_password_secret" {
  value = aws_secretsmanager_secret.app["ADMIN_PASSWORD"].name
}
