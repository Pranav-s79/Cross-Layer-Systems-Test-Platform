MEMORY
{
  flash (rx) : ORIGIN = 0x00000000, LENGTH = 256K
  ram (rwx)  : ORIGIN = 0x20000000, LENGTH = 64K
}
SECTIONS
{
  .text : { KEEP(*(.vectors)) *(.text* .rodata*) } > flash
  .data : { _data = .; *(.data*) . = ALIGN(4); _data_end = .; } > ram AT > flash
  _data_load = LOADADDR(.data);
  .bss (NOLOAD) : { _bss = .; *(.bss* COMMON) . = ALIGN(4); _bss_end = .; } > ram
  .noinit (NOLOAD) : { *(.noinit*) } > ram
  _stack = ORIGIN(ram) + LENGTH(ram);
  /DISCARD/ : { *(.ARM.*) *(.comment) }
}
