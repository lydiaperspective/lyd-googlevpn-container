# Pixel VPN SOCKS relay for Podman

This project lets **one proxy-aware Podman container** send TCP connections through a SOCKS5 proxy running on a physical Pixel phone. If the Pixel proxy app's own outgoing connections use VPN by Google, those connections can then leave through that VPN.

This does not install VPN by Google in a Linux container and does not turn the Pixel into a general VPN gateway. It does not spoof a device or account, or bypass Google's eligibility rules.

## What is verified, and what must be checked

Google lists VPN by Google for Pixel 7 and later, including Pixel 10, subject to account, region, and device eligibility. Google's help page also says USB and Wi-Fi tethering traffic is not protected by VPN by Google. This design therefore uses an app-level proxy on the Pixel, not tethering.

Android's general VPN routing documentation says app traffic normally follows the VPN unless the app binds its sockets to a particular network. Google also allows apps to be excluded from VPN by Google. **Google does not document that a specific proxy app's outbound connections use VPN by Google. Verify this on the actual Pixel 10 and proxy app before relying on it.**

References:

- <https://support.google.com/pixelphone/answer/2819573>
- <https://developer.android.com/develop/connectivity/vpn>
- <https://docs.podman.io/en/latest/markdown/podman-network-create.1.html>

## Traffic path

```text
target container
  -- SOCKS5 + remote DNS -->
internal-only Podman network
  --> relay container
  -- SOCKS5 over the host's ordinary network -->
Pixel 10 proxy app
  -- app-originated connection, if confirmed to use VPN by Google -->
internet
```

The target and relay share an internal-only network. The relay also joins a regular outbound network so it can reach the Pixel. The target has no regular outbound network, no published ports, and no usable DNS resolver. Its proxy endpoint is a fixed internal IP, and `socks5h` asks the Pixel-side proxy to resolve destination names.

The relay supports SOCKS5 CONNECT over TCP only. It does not support UDP ASSOCIATE, BIND, transparent interception, or arbitrary traffic from apps that ignore proxy settings. Such apps should fail to connect directly because their container has no external network.

## Requirements

- Podman with a Compose provider available through `podman compose`. Podman documents this command as a wrapper around an external Compose provider; confirm the provider on `lyd-opti`.
- A Pixel proxy app that accepts SOCKS5 connections from the host's private LAN and uses Android's normal network route for its own outbound sockets.
- VPN by Google enabled on the Pixel 10, and the proxy app **not** excluded under Settings → Network & internet → VPN → VPN by Google → Exclude selected apps.
- A stable private IPv4 address for the Pixel (reserve it in the router).
- A target image/app that supports SOCKS5 proxy configuration. Pulling images and building the relay image happen from the host's regular network, not through the Pixel.

Avoid exposing the Pixel proxy listener to the public internet. The SOCKS5 connection between `lyd-opti` and the Pixel is not encrypted by this project; use a trusted private LAN. The relay requires credentials from the target and can also authenticate to the Pixel proxy if that app supports it. Keep the local `.env` file private.

## Configure

1. On the Pixel, install and configure a SOCKS5 proxy app. Bind it only to the private LAN, enable authentication, and record its private IP, port, and credentials. Do not exclude this proxy app from VPN by Google.
2. Copy `.env.example` to `.env`. Set the Pixel proxy address and credentials, choose a long random relay username/password using only letters and numbers, and set `TARGET_IMAGE` to the image for the one container you want to route.
3. Check that `10.245.88.0/24` is unused on `lyd-opti` and on networks it connects to. If it is in use, change the subnet and relay IP together in `compose.yaml` and the target proxy URL below.
4. Configure the target application's native proxy setting if it has one. Otherwise pass `ALL_PROXY` / `all_proxy` as set in `compose.yaml`; the app must support SOCKS5 URLs with username/password and remote DNS.
5. Review the rendered Compose configuration locally before starting it. Keep `.env` private; rendered configuration includes credentials.

Start and stop only after reviewing the local configuration:

```sh
podman compose config
podman compose up --build -d
podman compose ps
podman compose down
```

The sample `target` service is a template for one application. To route an existing container, bring its image, command, volumes, and other required settings into this Compose project, then keep its service on `target_net` only. Recreate it with this network configuration; do not simply attach an already-running container to this network while leaving its other network attached. Do not use host networking. An additional network can restore a direct route around the relay.

## Required validation before using real traffic

1. From the Pixel proxy app, verify its public exit IP with VPN by Google enabled.
2. Repeat with VPN by Google paused. The proxy's exit path should change as expected. If it does not, stop: the proxy-to-VPN path has not been demonstrated.
3. From the target container, make a request through the configured SOCKS5 proxy and confirm its public exit IP matches the Pixel proxy check.
4. Stop the Pixel proxy and confirm the target request fails. Try a direct-IP request and a DNS lookup from the target; both should fail. If they succeed, do not use the setup until isolation is fixed.
5. Confirm another container on `lyd-opti` remains on its normal route.

This repository provides the relay and network boundary, but cannot independently verify which Android route the Pixel proxy app uses. VPN by Google's availability and protections remain subject to Google's device, account, region, and service requirements.
