# TCP server manual port allocation

## Manual configuration validation (S01)

A manual `TCP_Server_Base` construction now rejects a configuration that cannot form a valid manual range. `max_clients` must satisfy `0 < max_clients <= port_range_num`, `port_add_step` must be positive, and the complete range `[port - port_add_step * port_range_num, port + 1 + port_add_step * port_range_num]` must stay within `1..65535`, both before and after the server moves its base to avoid a recorded range. The endpoint values `1` and `65535` are accepted.

The constructor raises `ValueError` instead of clipping the range, switching to automatic mode, or recording an invalid range. A rejected configuration leaves no lock file and does not modify valid existing registrations. Automatic mode keeps its existing behavior.
