# TCP server manual port allocation

## Manual configuration validation (S01)

A manual `TCP_Server_Base` construction now rejects a configuration that cannot form a valid manual range. `max_clients` must satisfy `0 < max_clients <= port_range_num`, `port_add_step` must be positive, and the complete range `[port - port_add_step * port_range_num, port + 1 + port_add_step * port_range_num]` must stay within `1..65535`, both before and after the server moves its base to avoid a recorded range. The endpoint values `1` and `65535` are accepted.

The constructor raises `ValueError` instead of clipping the range, switching to automatic mode, or recording an invalid range. A rejected configuration leaves no lock file and does not modify valid existing registrations. Automatic mode keeps its existing behavior.

## Registration checks every live range (S02)

A manual server now applies its existing one-range avoidance rule to every live row in `server_port_info.log`, not only the last row. Ranges that only touch at an endpoint are avoided. When no live row overlaps the preferred range, the supplied port stays the base. The final `self.port` is used for the new record, the reserved-port list, both allocation cursors and the `min_port`/`max_port` bounds; the originally supplied port is no longer retained as reserved. With `port_add_step=1` and `port_range_num=3`, a second server configured for base `35509` records base `35517` (range `35514..35521`) and its first allocation is `35519`.
