# Japan East broker-egress proxy — the Azure analog of
# infra/aws/prod/egress_proxy_jp.tf's EC2 instance in ap-northeast-1. A small
# Container Instance running the same allowlisting forward-proxy role: only
# CONNECT to var.egress_jp_broker_hosts is permitted, so it cannot be used as
# general-purpose egress (see variables.tf's egress_jp_broker_hosts doc for
# the full ADR-082/ADR-043 chaining rationale, reused verbatim from the AWS
# root since the proxy CONTRACT is identical — only the compute substrate
# changes).
#
# Off by default (egress_jp_enabled=false), same "standing cost is zero until
# deliberately turned on" convention as the AWS root.

resource "azurerm_resource_group" "egress_jp" {
  count    = var.egress_jp_enabled ? 1 : 0
  name     = "${var.cluster_name}-egress-jp"
  location = var.egress_jp_location
  tags     = var.tags
}

resource "azurerm_virtual_network" "egress_jp" {
  count               = var.egress_jp_enabled ? 1 : 0
  name                = "${var.cluster_name}-egress-jp-vnet"
  location            = azurerm_resource_group.egress_jp[0].location
  resource_group_name = azurerm_resource_group.egress_jp[0].name
  address_space       = ["10.9.0.0/24"]
  tags                = var.tags
}

resource "azurerm_subnet" "egress_jp" {
  count                = var.egress_jp_enabled ? 1 : 0
  name                 = "${var.cluster_name}-egress-jp-subnet"
  resource_group_name  = azurerm_resource_group.egress_jp[0].name
  virtual_network_name = azurerm_virtual_network.egress_jp[0].name
  address_prefixes     = ["10.9.0.0/26"]

  delegation {
    name = "aci-delegation"
    service_delegation {
      name    = "Microsoft.ContainerInstance/containerGroups"
      actions = ["Microsoft.Network/virtualNetworks/subnets/action"]
    }
  }
}

resource "azurerm_public_ip" "egress_jp" {
  count               = var.egress_jp_enabled ? 1 : 0
  name                = "${var.cluster_name}-egress-jp-ip"
  location            = azurerm_resource_group.egress_jp[0].location
  resource_group_name = azurerm_resource_group.egress_jp[0].name
  allocation_method   = "Static"
  sku                 = "Standard"
  tags                = var.tags
}

# A NAT gateway gives the proxy container a single, stable outbound IP —
# ACI cannot bind a public IP directly while VNet-integrated, so the fixed
# egress identity brokers need for allowlisting comes from here instead,
# same NAT-gateway-for-a-fixed-egress-IP shape as network.tf's main-region
# gateway.
resource "azurerm_nat_gateway" "egress_jp" {
  count               = var.egress_jp_enabled ? 1 : 0
  name                = "${var.cluster_name}-egress-jp-natgw"
  location            = azurerm_resource_group.egress_jp[0].location
  resource_group_name = azurerm_resource_group.egress_jp[0].name
  sku_name            = "Standard"
  tags                = var.tags
}

resource "azurerm_nat_gateway_public_ip_association" "egress_jp" {
  count                = var.egress_jp_enabled ? 1 : 0
  nat_gateway_id       = azurerm_nat_gateway.egress_jp[0].id
  public_ip_address_id = azurerm_public_ip.egress_jp[0].id
}

resource "azurerm_subnet_nat_gateway_association" "egress_jp" {
  count          = var.egress_jp_enabled ? 1 : 0
  subnet_id      = azurerm_subnet.egress_jp[0].id
  nat_gateway_id = azurerm_nat_gateway.egress_jp[0].id
}

# Squid forward-proxy container, same allowlist contract as the EC2 proxy —
# configuration (the actual squid.conf allowlist rules) is injected via
# environment variable at container start, mirroring how the AWS EC2 module
# templates squid.conf from egress_jp_broker_hosts at boot.
resource "azurerm_container_group" "egress_jp" {
  count               = var.egress_jp_enabled ? 1 : 0
  name                = "${var.cluster_name}-egress-jp"
  location            = azurerm_resource_group.egress_jp[0].location
  resource_group_name = azurerm_resource_group.egress_jp[0].name
  os_type             = "Linux"
  ip_address_type     = "Private"
  subnet_ids          = [azurerm_subnet.egress_jp[0].id]
  restart_policy      = "Always"
  tags                = var.tags

  container {
    name   = "squid"
    image  = "ubuntu/squid:5.7-22.04_edge"
    cpu    = "0.5"
    memory = "0.5"

    ports {
      port     = 3128
      protocol = "TCP"
    }

    environment_variables = {
      RIVUS_EGRESS_ALLOWED_HOSTS = join(",", var.egress_jp_broker_hosts)
    }
  }
}
