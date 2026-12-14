provider "aws" {
  region = var.aws_region

  default_tags {
    tags = var.tags
  }
}

# Broker egress geo (ap-northeast-1). Hosts ONLY the forward proxy that
# geo-tagged strategies route order traffic through — no compute, no state.
# Everything else stays in var.aws_region.
provider "aws" {
  alias  = "egress_jp"
  region = var.egress_jp_region

  default_tags {
    tags = var.tags
  }
}

/*
 * K8s/Helm/kubectl providers — require EKS; commented out alongside eks.tf.
 * Restore by removing this comment wrapper.

provider "kubernetes" {
  host                   = module.eks.cluster_endpoint
  cluster_ca_certificate = base64decode(module.eks.cluster_certificate_authority_data)
  token                  = data.aws_eks_cluster_auth.this.token
}

provider "helm" {
  kubernetes {
    host                   = module.eks.cluster_endpoint
    cluster_ca_certificate = base64decode(module.eks.cluster_certificate_authority_data)
    token                  = data.aws_eks_cluster_auth.this.token
  }
}

provider "kubectl" {
  host                   = module.eks.cluster_endpoint
  cluster_ca_certificate = base64decode(module.eks.cluster_certificate_authority_data)
  token                  = data.aws_eks_cluster_auth.this.token
  load_config_file       = false
}

data "aws_eks_cluster_auth" "this" {
  name = module.eks.cluster_name
}

*/

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  cloudflare_disabled_api_token = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
}

provider "cloudflare" {
  api_token = var.cloudflare_api_token != "" ? var.cloudflare_api_token : local.cloudflare_disabled_api_token
}
