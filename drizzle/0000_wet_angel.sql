CREATE TABLE `saved_sites` (
	`owner_key` text NOT NULL,
	`site_id` text NOT NULL,
	`payload` text NOT NULL,
	`format_version` integer DEFAULT 1 NOT NULL,
	`revision` integer DEFAULT 1 NOT NULL,
	`created_at` text NOT NULL,
	`updated_at` text NOT NULL,
	`stored_at` text NOT NULL,
	PRIMARY KEY(`owner_key`, `site_id`)
);
--> statement-breakpoint
CREATE INDEX `saved_sites_owner_updated_idx` ON `saved_sites` (`owner_key`,`updated_at`);
--> statement-breakpoint
CREATE TABLE `saved_site_tombstones` (
	`owner_key` text NOT NULL,
	`site_id` text NOT NULL,
	`deleted_at` text NOT NULL,
	PRIMARY KEY(`owner_key`, `site_id`)
);
--> statement-breakpoint
CREATE TABLE `saved_site_operations` (
	`owner_key` text NOT NULL,
	`site_id` text NOT NULL,
	`operation_id` text NOT NULL,
	`operation` text NOT NULL,
	`expected_revision` integer NOT NULL,
	`created_at` text NOT NULL,
	`expires_at` text,
	PRIMARY KEY(`owner_key`, `site_id`),
	CONSTRAINT `saved_site_operations_operation_check` CHECK (`operation` IN ('delete', 'canonical-sync'))
);
