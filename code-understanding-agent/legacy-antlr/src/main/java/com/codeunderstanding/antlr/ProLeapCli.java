package com.codeunderstanding.antlr;

import java.io.File;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

import com.fasterxml.jackson.databind.ObjectMapper;
import io.proleap.cobol.CobolBaseVisitor;
import io.proleap.cobol.CobolParser;
import io.proleap.cobol.asg.metamodel.CompilationUnit;
import io.proleap.cobol.asg.metamodel.Program;
import io.proleap.cobol.asg.metamodel.data.datadescription.DataDescriptionEntry;
import io.proleap.cobol.asg.params.impl.CobolParserParamsImpl;
import io.proleap.cobol.asg.runner.impl.CobolParserRunnerImpl;
import io.proleap.cobol.preprocessor.CobolPreprocessor.CobolSourceFormatEnum;

public final class ProLeapCli {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Pattern FREE_DIRECTIVE =
            Pattern.compile("(?im)^\\s*>>SOURCE\\s+FORMAT\\s+FREE\\b");
    private static final Pattern FIXED_SEQUENCE =
            Pattern.compile("(?m)^(?:\\d{6}| {6})[ */-]");

    private ProLeapCli() {}

    public static void main(String[] args) throws Exception {
        List<Map<String, Object>> results = new ArrayList<>();
        List<File> copybookDirectories = new ArrayList<>();
        File input = null;
        for (int index = 0; index < args.length; index++) {
            String arg = args[index];
            if ("--file".equals(arg)) {
                if (input != null) {
                    results.add(analyze(input, copybookDirectories));
                }
                if (index + 1 >= args.length) {
                    throw new IllegalArgumentException("Missing value for --file");
                }
                input = new File(args[++index]);
                copybookDirectories = new ArrayList<>();
            } else if ("--copybook-dir".equals(arg) && input != null) {
                if (index + 1 >= args.length) {
                    throw new IllegalArgumentException("Missing value for --copybook-dir");
                }
                copybookDirectories.add(new File(args[++index]));
            } else {
                throw new IllegalArgumentException("Unexpected argument: " + arg);
            }
        }
        if (input != null) {
            results.add(analyze(input, copybookDirectories));
        }
        System.out.println(JSON.writeValueAsString(results));
    }

    private static Map<String, Object> analyze(File file, List<File> copybookDirectories) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("file", file.getAbsolutePath());
        List<Map<String, Object>> facts = new ArrayList<>();
        result.put("facts", facts);
        try {
            String source = Files.readString(file.toPath());
            CobolSourceFormatEnum format = detectFormat(source);
            CobolParserParamsImpl params = new CobolParserParamsImpl();
            params.setFormat(format);
            List<File> allCopybookDirectories = new ArrayList<>();
            allCopybookDirectories.add(file.getParentFile());
            for (File directory : copybookDirectories) {
                if (!allCopybookDirectories.contains(directory)) {
                    allCopybookDirectories.add(directory);
                }
            }
            params.setCopyBookDirectories(allCopybookDirectories);
            Program program = new CobolParserRunnerImpl().analyzeFile(file, params);
            for (CompilationUnit unit : program.getCompilationUnits()) {
                new CobolBaseVisitor<Void>() {
                    private Void add(String kind, String value, int line) {
                        Map<String, Object> fact = new LinkedHashMap<>();
                        fact.put("kind", kind);
                        fact.put("value", value);
                        fact.put("line", line);
                        facts.add(fact);
                        return null;
                    }

                    @Override
                    public Void visitProgramIdParagraph(
                            CobolParser.ProgramIdParagraphContext context) {
                        return add("program_id", context.programName().getText(),
                                context.getStart().getLine());
                    }

                    @Override
                    public Void visitDataDescriptionEntryFormat1(
                            CobolParser.DataDescriptionEntryFormat1Context context) {
                        Object element = program.getASGElementRegistry().getASGElement(context);
                        if (element instanceof DataDescriptionEntry) {
                            return add("data_item", ((DataDescriptionEntry) element).getName(),
                                    context.getStart().getLine());
                        }
                        return visitChildren(context);
                    }

                    @Override
                    public Void visitCallStatement(CobolParser.CallStatementContext context) {
                        return add("call_statement", context.getText(),
                                context.getStart().getLine());
                    }

                    @Override
                    public Void visitPerformStatement(CobolParser.PerformStatementContext context) {
                        return add("perform_statement", context.getText(),
                                context.getStart().getLine());
                    }
                }.visit(unit.getCtx());
            }
            result.put("status", "success");
            result.put("source_format", format.name().toLowerCase());
        } catch (Exception error) {
            result.put("status", "parse_error");
            result.put("error", error.getMessage() == null
                    ? error.getClass().getSimpleName() : error.getMessage());
        }
        return result;
    }

    private static CobolSourceFormatEnum detectFormat(String source) {
        if (FREE_DIRECTIVE.matcher(source).find()) {
            return CobolSourceFormatEnum.TANDEM;
        }
        if (FIXED_SEQUENCE.matcher(source).find()) {
            return CobolSourceFormatEnum.FIXED;
        }
        return CobolSourceFormatEnum.TANDEM;
    }
}
