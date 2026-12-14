resource "azurerm_resource_group" "rivus" {
  name     = local.resource_group_name
  location = var.azure_location
  tags     = var.tags
}

resource "azurerm_virtual_network" "rivus" {
  name                = "${var.cluster_name}-vnet"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  address_space       = [var.vnet_cidr]
  tags                = var.tags
}

# Container Apps environment subnet — delegated, per Azure's requirement for
# VNet-integrated Container Apps environments.
resource "azurerm_subnet" "app" {
  name                 = "${var.cluster_name}-app-subnet"
  resource_group_name  = azurerm_resource_group.rivus.name
  virtual_network_name = azurerm_virtual_network.rivus.name
  address_prefixes     = [var.app_subnet_cidr]

  delegation {
    name = "container-apps-delegation"
    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

# Azure Batch pool subnet — the direct analog of the AWS root's Batch
# compute-environment subnets (module.vpc.private_subnets in batch.tf).
resource "azurerm_subnet" "batch" {
  name                 = "${var.cluster_name}-batch-subnet"
  resource_group_name  = azurerm_resource_group.rivus.name
  virtual_network_name = azurerm_virtual_network.rivus.name
  address_prefixes     = [var.batch_subnet_cidr]
}

# Data subnet for private endpoints — Blob Storage + Postgres Flexible
# Server, mirroring the AWS root's VPC-interior access to S3 (via gateway
# endpoint, vpc_endpoints.tf) and RDS/Postgres (private subnet).
resource "azurerm_subnet" "data" {
  name                 = "${var.cluster_name}-data-subnet"
  resource_group_name  = azurerm_resource_group.rivus.name
  virtual_network_name = azurerm_virtual_network.rivus.name
  address_prefixes     = [var.data_subnet_cidr]

  private_endpoint_network_policies = "Enabled"
}

resource "azurerm_public_ip" "nat" {
  name                = "${var.cluster_name}-nat-ip"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = var.tags
}

# NAT gateway — the direct analog of the AWS root's VPC NAT gateway, giving
# the Batch pool and Container Apps outbound internet (vendor market-data
# APIs, ACR pulls) without public IPs on individual nodes.
resource "azurerm_nat_gateway" "rivus" {
  name                = "${var.cluster_name}-natgw"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  sku_name            = "Standard"
  tags                = var.tags
}

resource "azurerm_nat_gateway_public_ip_association" "rivus" {
  nat_gateway_id       = azurerm_nat_gateway.rivus.id
  public_ip_address_id = azurerm_public_ip.nat.id
}

resource "azurerm_subnet_nat_gateway_association" "batch" {
  subnet_id      = azurerm_subnet.batch.id
  nat_gateway_id = azurerm_nat_gateway.rivus.id
}

resource "azurerm_subnet_nat_gateway_association" "app" {
  subnet_id      = azurerm_subnet.app.id
  nat_gateway_id = azurerm_nat_gateway.rivus.id
}

# Private DNS zones + endpoints for Blob Storage and Postgres — the Azure
# analog of the AWS root's VPC gateway/interface endpoints
# (vpc_endpoints.tf): traffic between the app/batch subnets and Blob/Postgres
# stays on the Microsoft backbone instead of transiting the public internet.
resource "azurerm_private_dns_zone" "blob" {
  name                = "privatelink.blob.core.windows.net"
  resource_group_name = azurerm_resource_group.rivus.name
  tags                = var.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "blob" {
  name                  = "${var.cluster_name}-blob-link"
  resource_group_name   = azurerm_resource_group.rivus.name
  private_dns_zone_name = azurerm_private_dns_zone.blob.name
  virtual_network_id    = azurerm_virtual_network.rivus.id
  tags                  = var.tags
}

resource "azurerm_private_dns_zone" "postgres" {
  name                = "privatelink.postgres.database.azure.com"
  resource_group_name = azurerm_resource_group.rivus.name
  tags                = var.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "postgres" {
  name                  = "${var.cluster_name}-postgres-link"
  resource_group_name   = azurerm_resource_group.rivus.name
  private_dns_zone_name = azurerm_private_dns_zone.postgres.name
  virtual_network_id    = azurerm_virtual_network.rivus.id
  tags                  = var.tags
}

resource "azurerm_private_endpoint" "blob" {
  name                = "${var.cluster_name}-blob-pe"
  location            = azurerm_resource_group.rivus.location
  resource_group_name = azurerm_resource_group.rivus.name
  subnet_id           = azurerm_subnet.data.id
  tags                = var.tags

  private_service_connection {
    name                           = "${var.cluster_name}-blob-psc"
    private_connection_resource_id = azurerm_storage_account.rivus.id
    subresource_names              = ["blob"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "blob-dns-zone-group"
    private_dns_zone_ids = [azurerm_private_dns_zone.blob.id]
  }
}
