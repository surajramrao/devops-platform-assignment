# Database subnets are isolated. CNI NetworkPolicy further limits pod egress.
resource "aws_security_group" "data" {
  for_each    = toset(["postgres", "redis"])
  name_prefix = "${var.stack}-${each.key}-"
  description = "Only this stack can initiate data connections"
  vpc_id      = module.vpc.vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "data" {
  for_each                     = { postgres = 5432, redis = 6379 }
  security_group_id            = aws_security_group.data[each.key].id
  referenced_security_group_id = module.eks.node_security_group_id
  ip_protocol                  = "tcp"
  from_port                    = each.value
  to_port                      = each.value
}

resource "aws_db_parameter_group" "pg" {
  family      = "postgres16"
  name_prefix = "${var.stack}-"
  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
}

resource "aws_db_instance" "primary" {
  identifier                      = var.stack
  engine                          = "postgres"
  engine_version                  = "16"
  instance_class                  = "db.r6g.large"
  allocated_storage               = 100
  max_allocated_storage           = 500
  storage_type                    = "gp3"
  storage_encrypted               = true
  username                        = "dbbootstrap"
  manage_master_user_password     = true
  db_subnet_group_name            = module.vpc.database_subnet_group_name
  parameter_group_name            = aws_db_parameter_group.pg.name
  vpc_security_group_ids          = [aws_security_group.data["postgres"].id]
  publicly_accessible             = false
  multi_az                        = true
  backup_retention_period         = 14
  copy_tags_to_snapshot           = true
  deletion_protection             = true
  skip_final_snapshot             = false
  final_snapshot_identifier       = "${var.stack}-final"
  enabled_cloudwatch_logs_exports = ["postgresql"]
}

resource "aws_elasticache_subnet_group" "queue" {
  name       = var.stack
  subnet_ids = module.vpc.database_subnets
}

resource "aws_elasticache_parameter_group" "queue" {
  name   = "${var.stack}-queue"
  family = "redis7"
  parameter {
    name  = "maxmemory-policy"
    value = "noeviction"
  }
}

resource "aws_elasticache_replication_group" "queue" {
  replication_group_id       = var.stack
  description                = "Regional work queue"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = "cache.r6g.large"
  num_cache_clusters         = 3
  automatic_failover_enabled = true
  multi_az_enabled           = true
  transit_encryption_enabled = true
  at_rest_encryption_enabled = true
  user_group_ids             = [var.redis_user_group]
  subnet_group_name          = aws_elasticache_subnet_group.queue.name
  parameter_group_name       = aws_elasticache_parameter_group.queue.name
  security_group_ids         = [aws_security_group.data["redis"].id]
  snapshot_retention_limit   = 7
}

resource "aws_secretsmanager_secret" "workload" {
  for_each                = toset(["api", "worker", "scaler"])
  name                    = "platform/${var.stack}/${each.key}"
  recovery_window_in_days = 30
}

output "platform" {
  description = "Non-secret bindings for a regional installer."
  value = {
    name          = module.eks.cluster_name
    data_cidrs    = module.vpc.database_subnets_cidr_blocks
    queue_host    = aws_elasticache_replication_group.queue.primary_endpoint_address
    database_host = aws_db_instance.primary.address
    secrets       = { for k, s in aws_secretsmanager_secret.workload : k => s.arn }
  }
}
