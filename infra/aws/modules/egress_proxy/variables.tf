variable "resource_name_prefix" {
  description = "Name prefix for every resource in this module (e.g. \"rivus-egress-jp\")."
  type        = string
}

variable "vpc_cidr" {
  description = "CIDR for the egress VPC. Must not overlap the primary VPC — this module never peers, but a non-overlapping range keeps a future peering option open."
  type        = string
  default     = "10.90.0.0/16"
}

variable "azs" {
  description = "Availability zones for the public subnets. Two AZs so the ASG can relaunch into the second when one is impaired; only one instance runs at a time."
  type        = list(string)
}

variable "allowed_source_cidrs" {
  description = <<-EOT
    Source CIDRs permitted to reach the proxy port. This is the primary access
    control and MUST be narrow — an open forward proxy is discovered and abused
    within hours. Expected value is the primary region's NAT gateway EIP as a
    /32. Validated non-empty and reject-all-traffic below.
  EOT
  type        = list(string)

  validation {
    condition     = length(var.allowed_source_cidrs) > 0
    error_message = "allowed_source_cidrs must not be empty — that would create a proxy reachable by nobody, or (if later widened) an open proxy."
  }

  validation {
    # Prefix length, not a literal blocklist: rejecting only the exact string
    # "0.0.0.0/0" still admits ["0.0.0.0/1", "128.0.0.0/1"], which is the whole
    # internet in two entries. /24 is the loosest range with any plausible
    # legitimate use here; the expected value is a single /32.
    condition     = alltrue([for c in var.allowed_source_cidrs : tonumber(split("/", c)[1]) >= 24])
    error_message = "Every allowed_source_cidrs entry must be /24 or narrower — anything broader is effectively an open forward proxy."
  }
}

variable "proxy_port" {
  description = "TCP port the forward proxy listens on."
  type        = number
  default     = 3128
}

variable "allowed_destination_hosts" {
  description = <<-EOT
    Broker hostnames the proxy will CONNECT to. Everything else is denied, so a
    compromised job cannot use the proxy as a general-purpose egress laundry.
    Matched as destination domains (squid dstdomain), so a leading dot covers
    subdomains.
  EOT
  type        = list(string)

  validation {
    condition     = length(var.allowed_destination_hosts) > 0
    error_message = "allowed_destination_hosts must not be empty — the proxy would deny all traffic."
  }
}

variable "allowed_destination_ports" {
  description = <<-EOT
    Destination ports the proxy will CONNECT to. The OTHER half of the same
    allowlist as allowed_destination_hosts: a CONNECT target is a (host, port)
    pair, and squid evaluates `http_access deny CONNECT !SSL_ports` BEFORE the
    allow rule, so an allowlisted host on an unlisted port is refused exactly
    like a host that was never listed -- TCP_DENIED/403, HIER_NONE, 0ms, no
    upstream socket opened.

    This is a variable rather than a literal in the boot script because that is
    what gives the port axis the same review surface the host axis already has.
    `wss://ws.okx.com:8443` (OKX's published WebSocket port) was denied in prod
    while `www.okx.com:443` succeeded on the same launch, past a single
    `.okx.com` host entry that looked correct -- because nothing prompted anyone
    to ask which ports the listed hosts actually answer on.

    Only ports a CHAINED venue connects to belong here. A venue reached
    directly (a reference-data feed under a geo-tagged strategy) never presents
    a CONNECT to this proxy at all.
  EOT
  type        = list(number)

  validation {
    condition     = length(var.allowed_destination_ports) > 0
    error_message = "allowed_destination_ports must not be empty — every CONNECT would be denied."
  }
}

variable "instance_type" {
  description = "Proxy instance type. A CONNECT tunnel for order traffic is negligible work; t4g.nano is sized for cost, not throughput."
  type        = string
  default     = "t4g.nano"
}

variable "proxy_credentials_secret_arn" {
  description = "Secrets Manager ARN holding the proxy's basic-auth credentials as JSON {\"username\":..,\"password\":..}. Read at boot by the instance; never rendered into user-data or a launch template."
  type        = string
}

variable "proxy_credentials_secret_region" {
  description = "Region of proxy_credentials_secret_arn. Usually the PRIMARY region, not this module's — the secret is co-located with the rest of the rivus/{env}/* secrets so the application's loader can find it, and this instance reads it cross-region once at boot."
  type        = string
}

variable "tags" {
  description = "Tags applied to every resource."
  type        = map(string)
  default     = {}
}
