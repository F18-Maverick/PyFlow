# TCP server manual port allocation

## Manual configuration validation (S01)

A manual `TCP_Server_Base` construction now rejects a configuration that cannot form a valid manual range. `max_clients` must satisfy `0 < max_clients <= port_range_num`, `port_add_step` must be positive, and the complete range `[port - port_add_step * port_range_num, port + 1 + port_add_step * port_range_num]` must stay within `1..65535`, both before and after the server moves its base to avoid a recorded range. The endpoint values `1` and `65535` are accepted.

The constructor raises `ValueError` instead of clipping the range, switching to automatic mode, or recording an invalid range. A rejected configuration leaves no lock file and does not modify valid existing registrations. Automatic mode keeps its existing behavior.

## Registration checks every live range (S02)

A manual server now applies its existing one-range avoidance rule to every live row in `server_port_info.log`, not only the last row. Ranges that only touch at an endpoint are avoided. When no live row overlaps the preferred range, the supplied port stays the base. The final `self.port` is used for the new record, the reserved-port list, both allocation cursors and the `min_port`/`max_port` bounds; the originally supplied port is no longer retained as reserved. With `port_add_step=1` and `port_range_num=3`, a second server configured for base `35509` records base `35517` (range `35514..35521`) and its first allocation is `35519`.

## Manual loans are unique and returned by direction (S03)

A manual server keeps one loan table. Upward candidates are `self.port + 1 + k * port_add_step` for `k = 0..port_range_num`; downward candidates are `self.port - k * port_add_step` for `k = 1..port_range_num`. Upward allocation is tried first, in the order `k = 1..port_range_num`, then `self.port + 1`, followed by downward allocation in `k = 1..port_range_num` order. Forward allocation and the full-range rescan skip every lent candidate, and the upward and downward rescans include `max_port` and `min_port` respectively. The candidates total `2 * port_range_num + 1`; numbers between candidates when the step is greater than 1 are not borrowable. With base `35509`, step 2 and two range steps, the first allocations are `35512, 35514, 35510, 35507, 35505`.

`pfree(port)` returns one concrete loan and adjusts only the cursor for its direction. The main port, zero, out-of-range, unborrowed and already-returned numbers are ignored without changing the table, cursors or registration. A valid return wakes waiting `palloc()` calls; when every candidate is lent, allocation waits for a return with no fixed timeout. After a returned number is lent again, a second `pfree` with the old number is caller misuse and can release the new loan.

## Server stop is terminal for port loans and extensions (S05)

`TCP_Server_Base.stop()` is terminal. Waiting and later `palloc()` calls return `None` in both automatic and manual mode, and a returned `None` cancels file, public-key and relay work instead of binding port `0`. While the Server is running, `0` still requests an OS-assigned port. A stopped Server cannot restart, and creating a temporary listener or client raises `RuntimeError` even with an explicit port. A manual range with outstanding loans remains registered after stop until the last loan is returned; the main listening-port reservation is not a loan. A valid `pfree` after stop still releases a loan, and the last one removes the retained record once without deleting another instance's row even if its number is reused. Temporary sockets already delivered to their holders stay with them, and `stop()` does not wait for unrelated extensions. A single control-connection disconnect is not a stop. The custom-task drain rules are unchanged.

## Startup skips all-privileged ranges (S06)

Manual registration first applies the Q4 checks. After ordinary recorded-range avoidance, a range whose data candidates are all privileged on the local address is skipped; the main port and whole range move together, preserving the step size and step count. If no complete free compliant range exists, `_alloc_port` releases the registry lock, waits, and rechecks; it writes no partial registration and opens no listener while waiting. The final `self.port` is the main port used by `start_TCP_Server()`. An invalid configuration or an ordinary avoidance result outside `1..65535` still raises `ValueError`; waiting for a compliant range is not a configuration error. Client range selection is unchanged.

## Server borrowing checks privilege and trial-binds (S07)

Manual server `palloc()` selects upward-first and then downward candidates that are neither lent nor already skipped by the call, releases the loan condition, and trial-binds the candidate on `self.host` with the client's exclusive local-binding rules. A bind conflict or privileged candidate is skipped. A successful probe reacquires the condition and rechecks stop, the current floor and that the number is still unloaned before recording the loan; the probe socket closes. If all nonprivileged candidates are lent or temporarily occupied, the call waits in the same range and does not move the main port or raise `PermissionError`. If the running range has no unprivileged data candidate, new and waiting borrows raise `PermissionError`; the registration, existing loans, main listener and control connections remain, and later calls recheck the floor so restoring it lets the same Server borrow again without restart or reconnect. Bare `palloc()` returns only a number and the probe is not a reservation; callers bind and return the loan. Automatic mode still returns `0`; a stopped Server returns `None`. Client permission handling remains independent.
