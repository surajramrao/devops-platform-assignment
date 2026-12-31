terraform {
  required_version = ">= 1.11, < 2.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.35.1"
    }
  }
  backend "s3" {
    encrypt      = true
    use_lockfile = true
  }
}

provider "aws" {
  region              = var.region
  allowed_account_ids = [var.account_id]
  default_tags {
    tags = { Stack = var.stack, ManagedBy = "terraform", Residency = "EU" }
  }
}

variable "account_id" {
  type = string
  validation {
    condition     = can(regex("^[0-9]{12}$", var.account_id))
    error_message = "Supply the approved account ID."
  }
}

variable "stack" {
  type = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,22}[a-z0-9]$", var.stack)) && !strcontains(var.stack, "--")
    error_message = "Use a short DNS label without consecutive hyphens."
  }
}

variable "region" {
  type    = string
  default = "eu-west-1"
  validation {
    condition     = contains(["eu-west-1", "eu-central-1"], var.region)
    error_message = "Only approved EU destinations are allowed in this root."
  }
}

variable "kubernetes_version" {
  description = "A standard-support version preflighted in this region."
  type        = string
}

variable "access_role" {
  description = "Existing regional release role, mapped to namespace RBAC."
  type        = string
}

variable "runner_sg" {
  description = "Private regional runner security group in a connected VPC."
  type        = string
}

variable "redis_user_group" {
  description = "Pre-created RBAC user group, disabled default user and scoped ACLs."
  type        = string
  validation {
    condition     = length(trimspace(var.redis_user_group)) > 0
    error_message = "An authenticated Redis group is mandatory."
  }
}

variable "boundary_arn" {
  description = "Pre-approved permissions boundary for EKS service and node roles."
  type        = string
}

variable "vpc_cidr" {
  description = "Unique /16 from IPAM for the stack."
  type        = string
  validation {
    condition     = can(cidrnetmask(var.vpc_cidr)) && endswith(var.vpc_cidr, "/16") && startswith(var.vpc_cidr, "10.")
    error_message = "Allocate a private /16 in 10/8."
  }
}

data "aws_availability_zones" "available" {
  state = "available"
  filter {
    name   = "zone-type"
    values = ["availability-zone"]
  }
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "6.5.0"

  name             = var.stack
  cidr             = var.vpc_cidr
  azs              = slice(data.aws_availability_zones.available.names, 0, 3)
  private_subnets  = [for i in range(3) : cidrsubnet(var.vpc_cidr, 3, i)]
  public_subnets   = [for i in range(3) : cidrsubnet(var.vpc_cidr, 8, 128 + i)]
  database_subnets = [for i in range(3) : cidrsubnet(var.vpc_cidr, 8, 160 + i)]

  # Database subnets must never inherit the application NAT route.
  create_database_subnet_route_table     = true
  create_database_nat_gateway_route      = false
  create_database_internet_gateway_route = false

  enable_nat_gateway     = true
  one_nat_gateway_per_az = true
  enable_dns_hostnames   = true
  public_subnet_tags     = { "kubernetes.io/role/elb" = "1" }
  private_subnet_tags    = { "kubernetes.io/role/internal-elb" = "1" }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "21.10.1"

  name                                     = var.stack
  kubernetes_version                       = var.kubernetes_version
  vpc_id                                   = module.vpc.vpc_id
  subnet_ids                               = module.vpc.private_subnets
  endpoint_public_access                   = false
  endpoint_private_access                  = true
  enable_cluster_creator_admin_permissions = false
  iam_role_permissions_boundary            = var.boundary_arn
  enabled_log_types                        = ["api", "audit", "authenticator", "controllerManager", "scheduler"]
  enable_irsa                              = true
  deletion_protection                      = true

  security_group_additional_rules = {
    runner = {
      description              = "Regional release runner"
      protocol                 = "tcp"
      from_port                = 443
      to_port                  = 443
      type                     = "ingress"
      source_security_group_id = var.runner_sg
    }
  }
  access_entries = {
    release = {
      principal_arn     = var.access_role
      kubernetes_groups = ["release-${var.stack}"]
    }
  }
  addons = {
    coredns    = {}
    kube-proxy = {}
    vpc-cni = {
      before_compute       = true
      configuration_values = jsonencode({ enableNetworkPolicy = "true" })
    }
  }
  eks_managed_node_groups = {
    baseline = {
      instance_types                = ["m7i.2xlarge"]
      min_size                      = 3
      desired_size                  = 3
      max_size                      = 12
      iam_role_permissions_boundary = var.boundary_arn
      metadata_options = {
        http_endpoint               = "enabled"
        http_tokens                 = "required"
        http_put_response_hop_limit = 1
      }
    }
  }
}

output "cluster_endpoint" {
  description = "Match the approved regional installer context before creating resources."
  value       = module.eks.cluster_endpoint
}
