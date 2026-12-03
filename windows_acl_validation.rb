require 'digest'
require 'open3'
require 'rbconfig'
require 'tmpdir'

require 'fluent/test'
require 'fluent/plugin/buf_file'
require 'fluent/plugin/out_null'

FileChunk = Fluent::Plugin::Buffer::FileChunk

def windows_command(name, *args)
  path = File.join(ENV.fetch('SystemRoot'), 'System32', "#{name}.exe").tr('/', '\\')
  output, status = Open3.capture2e(path, *args)
  raise "#{name} failed (#{status.exitstatus}): #{output}" unless status.success?
  output
end

def verify_denied(path)
  yield
  raise "opening #{path} unexpectedly succeeded"
rescue Errno::EACCES => error
  raise unless error.message.include?(File.basename(path))
  error.class.name
end

def create_queued_chunk(directory, prefix, data)
  metadata = Fluent::Plugin::Buffer::Metadata.new(nil, 'lab.delivery', nil)
  chunk = FileChunk.new(metadata, File.join(directory, "#{prefix}.*.log"), :create)
  chunk.staged!
  chunk.append([data])
  chunk.commit
  chunk.enqueued!
  chunk.path
ensure
  chunk&.close
end

def snapshot(directory)
  Dir.children(directory).sort.to_h do |name|
    path = File.join(directory, name)
    [name, [File.size(path), File.mtime(path), Digest::SHA256.file(path).hexdigest]]
  end
end

def verify_restore_with_denied_read(directory, sid, format, expected_startup)
  Fluent::Test.setup

  healthy_path = create_queued_chunk(directory, 'buffer.00', 'healthy queued data')
  denied_path = if format == :modern
                  create_queued_chunk(directory, 'buffer.99', 'denied queued data')
                else
                  File.join(directory, "buffer.99.b#{'f' * 32}.log").tap do |path|
                    File.binwrite(path, 'legacy v0.12 queued data')
                  end
                end
  before = snapshot(directory)
  expected_files = [healthy_path, healthy_path + '.meta', denied_path]
  expected_files << denied_path + '.meta' if format == :modern
  raise "unexpected fixture: #{before.keys}" unless before.keys == expected_files.map { |p| File.basename(p) }.sort

  native_path = denied_path.tr('/', '\\')
  trustee = "*#{sid}"
  windows_command('icacls', native_path, '/deny', "#{trustee}:(RD)")
  begin
    raise 'File.readable? unexpectedly returned false' unless File.readable?(denied_path)
    denied_open = verify_denied(denied_path) { File.open(denied_path, 'rb', &:close) }
    puts "#{format}: File.readable?=true, direct binary open=#{denied_open}"

    buffer = Fluent::Plugin::FileBuffer.new
    buffer.owner = Fluent::Plugin::NullOutput.new
    config = Fluent::Config::Element.new('buffer', '', { 'path' => directory }, [])
    buffer.configure(config)
    if expected_startup == 'denied'
      result = verify_denied(denied_path) { buffer.start }
      puts "#{format}: FileBuffer#start=#{result}"
    else
      buffer.start
      paths = buffer.queue.map(&:path)
      raise "unexpected restored queue: #{paths}" unless paths.sort == [healthy_path, denied_path].sort
      denied_chunk = buffer.queue.find { |chunk| chunk.path == denied_path }
      result = verify_denied(denied_path) { denied_chunk.read }
      puts "#{format}: FileBuffer#start=success, first read=#{result}"
    end
  ensure
    windows_command('icacls', native_path, '/remove:d', trustee)
    buffer&.close
  end

  after = snapshot(directory)
  raise "buffer files changed: #{before.inspect} != #{after.inspect}" unless before == after
  puts "#{format}: both chunks and all #{after.size} data/metadata files retained with original sizes, mtimes and SHA-256 digests"
end

raise 'This test requires real Windows ACLs' unless Gem.win_platform?
expected_startup, expected_lib, format, directory = ARGV
raise 'Usage: windows_acl_validation.rb {denied|started} SOURCE_LIB' unless %w[denied started].include?(expected_startup) && expected_lib

unless directory
  # The baseline can hold a previously restored healthy file open when startup raises.
  # Clean up each temporary directory after its test process exits and releases the handles.
  %w[modern legacy].each do |chunk_format|
    Dir.mktmpdir('fluentd-acl-') do |temp_directory|
      system(RbConfig.ruby, '-rbundler/setup', '-I', expected_lib, __FILE__,
             expected_startup, expected_lib, chunk_format, temp_directory, exception: true)
    end
  end
  exit
end

actual_source = FileChunk.instance_method(:open).source_location.first
expected_source = File.join(expected_lib, 'fluent/plugin/buffer/file_chunk.rb')
raise "unexpected FileChunk source #{actual_source}" unless File.identical?(actual_source, expected_source)
puts RUBY_DESCRIPTION
puts "FileChunk source: #{actual_source}; sha256=#{Digest::SHA256.file(actual_source).hexdigest}"
sid = windows_command('whoami', '/user', '/fo', 'csv', '/nh')[/S-\d+(?:-\d+)+/]
raise 'whoami did not return the current user SID' unless sid

verify_restore_with_denied_read(directory, sid, format.to_sym, expected_startup)
