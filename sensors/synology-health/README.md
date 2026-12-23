# Synology health

Reads the state of a Synology NAS over SNMP v2c.

| `--check` | Channels |
| --- | --- |
| `system` | system status, temperature, free and available memory, load average, CPU fan status |
| `disk` | status and temperature of one disk |
| `volume` | status of one volume or storage pool |

## Set up

1. Enable SNMP v2c in DSM under **Control Panel**, **Terminal & SNMP**.
2. In the web platform open **Sensors**, select `synology-health` and create
   the variant `default` with the community. Use one variant per community
   and pass its name with `--profile`.
3. Deploy the sensor and add a Script v2 sensor per component in PRTG:

   ```text
   --host %host --check system
   --host %host --check disk --name "Disk 1"
   --host %host --check volume --name "Storage Pool 1"
   ```

Names are those in DSM, upper and lower case do not matter. If one does not
exist, the message lists what the NAS reports.

## Read the values

The status channels use the lookups `prtg.standardlookups.Synology.Status`,
`.DiskStatus` and `.RaidStatus` that ship with PRTG.

**Memory Free** is the unused share of memory and swap together, without
cache. PRTG's own Synology system sensor shows the same figure, so its limits
still fit. **Memory Available** is the share of memory alone that applications
can still get. It includes buffers and cache, because DSM gives them back on
demand. **Load Average** is the one-minute load, not a percentage. PRTG's
own Synology system sensor shows the same number times 100 as "CPU Load".

The sensor sets no limits. Add them to the channels in PRTG.

## When it fails

A run without a reading turns the sensor red instead of reporting zeros.
`no-answer` can also mean a wrong community, because SNMP agents stay silent
then. Every request is sent up to three times.

SNMP v2c sends the community unencrypted. On the probe it lies in a file the
probe's service user can read, so use a community with read access only.
