/*
 * k1slot: A/B slot selection, boot counter and kernel loading for the
 * Creality K1 (K1 OS U-Boot).
 *
 * The printer has two sets of partitions on the eMMC (sector numbers from
 * the stock GPT):
 *   slot 1: kernel  = p5 at sector 22528, rootfs  = p7
 *   slot 2: kernel2 = p6 at sector 38912, rootfs2 = p8
 * The active slot is named by a text marker in the ota partition (p1,
 * sector 2048): "ota:kernel" or "ota:kernel2". The stock SPL reads the same
 * marker, so both bootloaders agree on what the slots mean.
 *
 * What stock lacks is a boot counter: when k1_trial=1 in the environment,
 * every boot increments k1_bootcount and saves the environment; once it
 * passes k1_bootlimit the marker is pointed at the other slot and the trial
 * is cleared. A system that comes up far enough resets the counter with
 *   fw_setenv k1_trial 0; fw_setenv k1_bootcount 0
 * (k1os-slot does this on K1 OS). Stock firmware never touches the counter,
 * which is fine because nothing sets k1_trial=1 for it.
 *
 * A kernel that hangs without a panic would never be started again, so a
 * counted start can also get the watchdog: "k1slot load" starts it with k1_wdt
 * seconds right before the kernel is entered. k1_wdt is 0, off, unless
 * whoever arms the counter sets it (k1os-slot arm <seconds>): a kernel has to
 * know how to take a running watchdog over, and Datel OS's kernels before
 * datel-linux's "leave a watchdog the boot loader started as it is" are reset
 * by it within a second. A kernel
 * that gets nowhere is reset and counted; one that comes up takes the
 * watchdog over (Linux stops its clock as an unused one about 2 s in, and
 * systemd starts it again as its own). Only a counted start gets it: the
 * start after a fall back and every start without a trial run as before, so
 * stock, which knows nothing of a running watchdog, is never reset by it.
 *
 * This program is free software; you can redistribute it and/or
 * modify it under the terms of the GNU General Public License as
 * published by the Free Software Foundation; either version 2 of
 * the License, or (at your option) any later version.
 */

#include <common.h>
#include <command.h>
#include <mmc.h>
#include <image.h>
#include <environment.h>
#include <malloc.h>
#include <search.h>
#include <u-boot/crc.h>
#include <asm/io.h>
#include <asm/arch/wdt.h>

DECLARE_GLOBAL_DATA_PTR;

#define K1_SEC_OTA		2048
#define K1_SEC_KERNEL1		22528
#define K1_SEC_KERNEL2		38912
#define K1_KERNEL_SECTORS	16384	/* 8 MiB partitions */

#ifndef CONFIG_K1_LCM_DEFAULT
#define CONFIG_K1_LCM_DEFAULT	0
#endif

extern int saveenv(void);

/* Set by "k1slot select" when this start is one the counter counts. */
static int k1_counted;

/*
 * Start the SoC's watchdog as Linux's driver does. Its clock is the "RTC"
 * clock, which on this board is the 24 MHz crystal divided by 512 (there is no
 * 32768 Hz crystal), divided by 1024 again: 45 counts a second, 1431 s at most.
 * The X2000's compare register holds two values: the count that resets the
 * chip in its low half and an earlier one that only raises an interrupt in its
 * high half. Both get the same count, as in Linux when no pre-timeout is set;
 * a zero in the high half is a match from the first count on, and Linux
 * panics on that interrupt once systemd has armed the pre-timeout.
 */
static void k1_wdt_start(unsigned long seconds)
{
	unsigned long counts = seconds * (CONFIG_SYS_EXTAL / 512 / 1024);

	if (counts > 65535)
		counts = 65535;
	writel(TSCR_WDTSC, TCU_BASE + TCU_TSCR);	/* clock on */
	writel(0, WDT_BASE + WDT_TCER);
	writel(counts | (counts << 16), WDT_BASE + WDT_TDR);
	/* The counter cannot be written; TCSR_CLRZ clears it. */
	writel(TCSR_PRESCALE_1024 | TCSR_RTC_EN | TCSR_CLRZ, WDT_BASE + WDT_TCSR);
	writel(TCER_TCEN, WDT_BASE + WDT_TCER);
	printf("k1slot: watchdog started, %lu s for the kernel to come up\n", seconds);
}

/*
 * The environment and its backup.
 *
 * U-Boot keeps one copy of the environment (CONFIG_ENV_OFFSET, 64 sectors) and
 * takes the built-in defaults, without a word, whenever that copy cannot be
 * read or fails its CRC. The boot counter lives there, and a write that a
 * power cut broke off, or one read error at the start, must not end a trial.
 * So k1slot keeps a second copy right behind the first, in the same format
 * (fw_setenv in Linux and an older k1slot go on reading the first one):
 *
 *  - at "k1slot select", when U-Boot runs on its defaults (no k1_env_saved):
 *    the first copy is read again and used if it is valid after all; else a
 *    valid backup is imported and written back over the first copy; else the
 *    defaults are saved, but only where the first copy is blank, as the stock
 *    bootloader leaves it. A first copy that holds anything else is left
 *    alone and nothing is saved in this start.
 *  - whenever the first copy is valid and differs from the backup, the backup
 *    is brought up to it. Linux writes only the first copy, so the backup is
 *    at most one change behind.
 */
#define K1_ENV_SECTOR		(CONFIG_ENV_OFFSET / 512)
#define K1_ENV_SECTORS		(CONFIG_ENV_SIZE / 512)
#define K1_ENV_BACKUP_SECTOR	(K1_ENV_SECTOR + K1_ENV_SECTORS)

/* Set when the environment on the eMMC is unreadable but not blank. */
static int k1_env_frozen;

static int k1_env_valid(const unsigned char *buf)
{
	uint32_t crc;

	memcpy(&crc, buf, sizeof(crc));
	return crc == crc32(0, buf + sizeof(crc), CONFIG_ENV_SIZE - sizeof(crc));
}

static int k1_env_blank(const unsigned char *buf)
{
	unsigned int i;

	for (i = 0; i < CONFIG_ENV_SIZE; i++)
		if (buf[i])
			return 0;
	return 1;
}

static int k1_env_read(struct mmc *mmc, ulong sector, unsigned char *buf)
{
	return mmc->block_dev.block_read(0, sector, K1_ENV_SECTORS, buf)
		== K1_ENV_SECTORS;
}

static int k1_saveenv(void)
{
	if (k1_env_frozen) {
		printf("k1slot: the environment on the eMMC is not touched in this start\n");
		return 1;
	}
	return saveenv();
}

/* Bring the backup up to a valid first copy. */
static void k1_env_backup(struct mmc *mmc, unsigned char *first, unsigned char *backup)
{
	if (k1_env_frozen || !k1_env_read(mmc, K1_ENV_SECTOR, first) || !k1_env_valid(first))
		return;
	if (k1_env_read(mmc, K1_ENV_BACKUP_SECTOR, backup) &&
	    !memcmp(first, backup, CONFIG_ENV_SIZE))
		return;
	if (mmc->block_dev.block_write(0, K1_ENV_BACKUP_SECTOR, K1_ENV_SECTORS, first)
	    != K1_ENV_SECTORS)
		printf("k1slot: writing the environment's backup failed\n");
}

/*
 * U-Boot runs on its defaults. Returns 1 when something is to be saved: the
 * backup's contents, now imported, or the defaults of a first run.
 */
static int k1_env_recover(struct mmc *mmc, unsigned char *first, unsigned char *backup)
{
	const size_t len = CONFIG_ENV_SIZE - sizeof(uint32_t);
	int first_read = k1_env_read(mmc, K1_ENV_SECTOR, first);

	if (first_read && k1_env_valid(first) &&
	    himport_r(&env_htab, (char *)first + sizeof(uint32_t), len, '\0', 0, 0, NULL)) {
		/* It reads well now: the start's own read failed, or it is an
		 * environment that was never marked as saved. */
		if (getenv("k1_env_saved")) {
			printf("k1slot: environment read at the second try\n");
			return 0;
		}
		setenv("k1_env_saved", "1");
		return 1;
	}
	if (k1_env_read(mmc, K1_ENV_BACKUP_SECTOR, backup) && k1_env_valid(backup) &&
	    himport_r(&env_htab, (char *)backup + sizeof(uint32_t), len, '\0', 0, 0, NULL)) {
		printf("k1slot: environment restored from its backup\n");
		setenv("k1_env_saved", "1");
		return 1;
	}
	if (first_read && k1_env_blank(first)) {
		/* First run on a printer with no saved environment: store the
		 * built-in defaults so that fw_setenv in Linux finds a valid one. */
		setenv("k1_env_saved", "1");
		return 1;
	}
	printf("k1slot: the environment cannot be read and is not blank: "
	       "defaults for this start, nothing saved\n");
	k1_env_frozen = 1;
	return 0;
}

static struct mmc *k1_mmc(void)
{
	struct mmc *mmc = find_mmc_device(0);

	if (!mmc) {
		printf("k1slot: no mmc device 0\n");
		return NULL;
	}
	if (mmc_init(mmc)) {
		printf("k1slot: mmc 0 init failed\n");
		return NULL;
	}
	return mmc;
}

/* 1 or 2 from the marker, 0 for an unknown text, -1 on a read error */
static int k1_read_marker(struct mmc *mmc)
{
	ALLOC_CACHE_ALIGN_BUFFER(char, buf, 512);

	if (mmc->block_dev.block_read(0, K1_SEC_OTA, 1, buf) != 1)
		return -1;
	buf[511] = 0;
	if (!strncmp(buf, "ota:kernel2", 11))
		return 2;
	if (!strncmp(buf, "ota:kernel", 10))
		return 1;
	return 0;
}

static int k1_write_marker(struct mmc *mmc, int slot)
{
	ALLOC_CACHE_ALIGN_BUFFER(char, buf, 512);

	/* Same 512-byte block stock and k1os-slot write: text, two newlines, zeros. */
	memset(buf, 0, 512);
	strcpy(buf, slot == 2 ? "ota:kernel2\n\n" : "ota:kernel\n\n");
	if (mmc->block_dev.block_write(0, K1_SEC_OTA, 1, buf) != 1) {
		printf("k1slot: writing the ota marker failed\n");
		return -1;
	}
	printf("k1slot: ota marker now names slot %d\n", slot);
	return 0;
}

static int k1_other(int slot)
{
	return slot == 2 ? 1 : 2;
}

static void k1_export(int slot)
{
	setenv_ulong("k1_slot", slot);
	setenv_ulong("k1_root", slot == 2 ? 8 : 7);
}

/* mem=...: what the SPL found, capped at the 256 MiB the kernel maps at 0. */
static void k1_export_mem(void)
{
	char buf[32];
	unsigned long mb = gd->ram_size >> 20;

	if (mb == 0 || mb > 256)
		mb = 256;
	sprintf(buf, "%luM@0x0", mb);
	setenv("k1_mem", buf);
}

/*
 * lcm_id: left at CONFIG_K1_LCM_INFO_ADDR by the SPL after the RTOS ran.
 * k1_lcm_id in the environment is "auto" (use what the RTOS reported, or
 * k1_lcm_default when it reported nothing) or a fixed number. The result goes
 * to the run-time variable k1_lcm, so a later saveenv never freezes a detected
 * value into k1_lcm_id.
 */
static void k1_export_lcm(void)
{
	const char *cur = getenv("k1_lcm_id");
	unsigned long id = 0;
	int reported = 0;

#ifdef CONFIG_K1_LCM_INFO_ADDR
	if (readl(CONFIG_K1_LCM_INFO_ADDR) == CONFIG_K1_LCM_MAGIC) {
		id = readl(CONFIG_K1_LCM_INFO_ADDR + 4);
		reported = 1;
	}
#endif
	setenv_ulong("k1_lcm_detected", reported ? id : 0);
	if (cur && strcmp(cur, "auto")) {
		setenv("k1_lcm", cur);	/* fixed by the user */
		return;
	}
	if (!reported || id == 0)
		id = getenv_ulong("k1_lcm_default", 10, CONFIG_K1_LCM_DEFAULT);
	setenv_ulong("k1_lcm", id);
}

static int k1_select(struct mmc *mmc)
{
	int marker = k1_read_marker(mmc);
	int slot = marker > 0 ? marker : 1;
	unsigned long trial, count, limit;
	unsigned char *first = memalign(ARCH_DMA_MINALIGN, CONFIG_ENV_SIZE);
	unsigned char *backup = memalign(ARCH_DMA_MINALIGN, CONFIG_ENV_SIZE);
	int save = 0;

	if (marker <= 0)
		printf("k1slot: ota marker %s, using slot 1\n",
		       marker < 0 ? "unreadable" : "unknown");

	/* Before the counter is looked at: without k1_env_saved U-Boot runs on
	 * its defaults, and the real trial state may be in the backup. */
	if (first && backup && !getenv("k1_env_saved"))
		save = k1_env_recover(mmc, first, backup);

	trial = getenv_ulong("k1_trial", 10, 0);
	count = getenv_ulong("k1_bootcount", 10, 0);
	limit = getenv_ulong("k1_bootlimit", 10, 3);

	if (trial) {
		count++;
		if (limit && count > limit) {
			int other = k1_other(slot);

			printf("k1slot: slot %d did not confirm in %lu boots, "
			       "falling back to slot %d\n", slot, limit, other);
			if (k1_write_marker(mmc, other) == 0)
				slot = other;
			setenv_ulong("k1_fallback_from", marker);
			setenv("k1_trial", "0");
			count = 0;
		} else {
			printf("k1slot: trial boot %lu of %lu for slot %d\n",
			       count, limit, slot);
			k1_counted = 1;
		}
		setenv_ulong("k1_bootcount", count);
		save = 1;
	}

	if (save && k1_saveenv())
		printf("k1slot: saving the environment failed\n");
	if (first && backup)
		k1_env_backup(mmc, first, backup);
	free(first);
	free(backup);

	k1_export(slot);
	k1_export_mem();
	k1_export_lcm();
	printf("k1slot: booting slot %d (root mmcblk0p%s, mem %s, lcm_id %s)\n",
	       slot, getenv("k1_root"), getenv("k1_mem"), getenv("k1_lcm"));
	return 0;
}

/* Read the slot's xImage (legacy uImage) into addr; try the other slot if
 * its header or data CRC is bad. */
static int k1_load_one(struct mmc *mmc, int slot, ulong addr)
{
	ulong sec = slot == 2 ? K1_SEC_KERNEL2 : K1_SEC_KERNEL1;
	image_header_t *hdr = (image_header_t *)addr;
	ulong size, sectors;

	if (mmc->block_dev.block_read(0, sec, 1, hdr) != 1) {
		printf("k1slot: slot %d: cannot read the kernel header\n", slot);
		return -1;
	}
	if (!image_check_magic(hdr) || !image_check_hcrc(hdr)) {
		printf("k1slot: slot %d: no valid image header\n", slot);
		return -1;
	}
	size = image_get_image_size(hdr);
	sectors = (size + 511) / 512;
	if (sectors > K1_KERNEL_SECTORS) {
		printf("k1slot: slot %d: image of %lu bytes does not fit the partition\n",
		       slot, size);
		return -1;
	}
	if (mmc->block_dev.block_read(0, sec, sectors, hdr) != sectors) {
		printf("k1slot: slot %d: kernel read failed\n", slot);
		return -1;
	}
	if (!image_check_dcrc(hdr)) {
		printf("k1slot: slot %d: kernel data CRC error\n", slot);
		return -1;
	}
	printf("k1slot: slot %d: %s, %lu bytes at 0x%08lx\n",
	       slot, image_get_name(hdr), size, addr);
	setenv_hex("filesize", size);
	return 0;
}

static int k1_load(struct mmc *mmc, ulong addr)
{
	int slot = getenv_ulong("k1_slot", 10, 0);

	if (slot != 1 && slot != 2) {
		slot = k1_read_marker(mmc);
		if (slot <= 0)
			slot = 1;
		k1_export(slot);
	}
	if (k1_load_one(mmc, slot, addr) != 0) {
		/* The other slot is not the one on trial: no watchdog for it. */
		printf("k1slot: trying slot %d instead\n", k1_other(slot));
		if (k1_load_one(mmc, k1_other(slot), addr) != 0)
			return 1;
		k1_export(k1_other(slot));
		k1_counted = 0;
	}
	/* Milliseconds since U-Boot started its timer, for the kernel command
	 * line (k1_ubms=): what the bootloader's second stage costs a start. */
	setenv_ulong("k1_ms", get_timer(0));
	if (k1_counted) {
		unsigned long wdt = getenv_ulong("k1_wdt", 10, 0);

		if (wdt)
			k1_wdt_start(wdt);
	}
	return 0;
}

static int k1_status(struct mmc *mmc)
{
	int marker = k1_read_marker(mmc);

	printf("ota marker:   %s\n", marker == 2 ? "ota:kernel2 (slot 2)" :
	       marker == 1 ? "ota:kernel (slot 1)" : "unknown");
	printf("k1_trial:     %s\n", getenv("k1_trial") ? getenv("k1_trial") : "0");
	printf("k1_bootcount: %s of k1_bootlimit %s\n",
	       getenv("k1_bootcount") ? getenv("k1_bootcount") : "0",
	       getenv("k1_bootlimit") ? getenv("k1_bootlimit") : "3");
#ifdef CONFIG_K1_LCM_INFO_ADDR
	if (readl(CONFIG_K1_LCM_INFO_ADDR) == CONFIG_K1_LCM_MAGIC)
		printf("lcm_id:       %u (from the RTOS)\n",
		       readl(CONFIG_K1_LCM_INFO_ADDR + 4));
	else
		printf("lcm_id:       not reported by the SPL\n");
#endif
	return 0;
}

static int do_k1slot(cmd_tbl_t *cmdtp, int flag, int argc, char * const argv[])
{
	struct mmc *mmc = k1_mmc();

	if (!mmc)
		return 1;

	if (argc < 2 || !strcmp(argv[1], "status"))
		return k1_status(mmc);

	if (!strcmp(argv[1], "select"))
		return k1_select(mmc);

	if (!strcmp(argv[1], "load")) {
		ulong addr = argc > 2 ? simple_strtoul(argv[2], NULL, 16)
				      : getenv_ulong("loadaddr", 16, CONFIG_SYS_LOAD_ADDR);
		return k1_load(mmc, addr);
	}

	if (!strcmp(argv[1], "marker")) {
		int slot;

		if (argc < 3) {
			slot = k1_read_marker(mmc);
			printf("%d\n", slot);
			return slot > 0 ? 0 : 1;
		}
		slot = simple_strtoul(argv[2], NULL, 10);
		if (slot != 1 && slot != 2)
			return CMD_RET_USAGE;
		if (k1_write_marker(mmc, slot))
			return 1;
		/* A slot switched to from here is on trial until it confirms. */
		setenv("k1_trial", "1");
		setenv("k1_bootcount", "0");
		return k1_saveenv() ? 1 : 0;
	}

	if (!strcmp(argv[1], "wdt")) {
		/* By hand, to see the watchdog work: "k1slot wdt 20; sleep 60". */
		if (argc < 3)
			return CMD_RET_USAGE;
		k1_wdt_start(simple_strtoul(argv[2], NULL, 10));
		return 0;
	}

	if (!strcmp(argv[1], "confirm")) {
		setenv("k1_trial", "0");
		setenv("k1_bootcount", "0");
		return k1_saveenv() ? 1 : 0;
	}

	return CMD_RET_USAGE;
}

U_BOOT_CMD(
	k1slot, 3, 0, do_k1slot,
	"Creality K1 A/B slot selection",
	"status          - show the ota marker and the boot counter\n"
	"k1slot select          - pick the slot (marker + counter); sets k1_slot, k1_root, k1_mem, k1_lcm\n"
	"k1slot load [addr]     - read the slot's xImage to addr (default ${loadaddr});\n"
	"                         a counted start gets the watchdog (k1_wdt seconds)\n"
	"k1slot marker [1|2]    - show or set the ota marker (setting starts a trial)\n"
	"k1slot confirm         - end the trial: k1_trial=0, k1_bootcount=0, saveenv\n"
	"k1slot wdt <seconds>   - start the watchdog now (a test: nothing stops it again)"
);
