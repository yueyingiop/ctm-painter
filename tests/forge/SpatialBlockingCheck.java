import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Proxy;
import java.util.HashSet;
import java.util.Set;

import net.minecraft.SharedConstants;
import net.minecraft.client.resources.model.BakedModel;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.BlockAndTintGetter;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraftforge.client.model.data.ModelData;
import net.minecraftforge.client.model.data.ModelProperty;

/** Executes the generated model's actual neighbor calculation in a small world. */
public final class SpatialBlockingCheck {
    private static int checks;

    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Exception {
        SharedConstants.tryDetectVersion();
        // Initialize block states in this standalone test without starting Forge networking.
        Field bootstrapFlag = Bootstrap.class.getDeclaredField("isBootstrapped");
        bootstrapFlag.setAccessible(true);
        bootstrapFlag.setBoolean(null, true);
        Class<?> modelClass = Class.forName(args[0] + "$ConnectedModel");
        Constructor<?> constructor = modelClass.getDeclaredConstructor(
                BakedModel.class, BakedModel[][].class, boolean[].class);
        constructor.setAccessible(true);
        Field propertyField = modelClass.getDeclaredField("FACE_MASKS");
        propertyField.setAccessible(true);
        ModelProperty<int[]> property = (ModelProperty<int[]>) propertyField.get(null);
        boolean[] blocking = new boolean[6];
        BakedModel fallback = (BakedModel) Proxy.newProxyInstance(BakedModel.class.getClassLoader(),
                new Class<?>[]{BakedModel.class}, (proxy, method, arguments) -> null);
        BakedModel model = (BakedModel) constructor.newInstance(fallback, new BakedModel[6][256], blocking);
        Set<BlockPos> cells = new HashSet<>();
        BlockState state = Blocks.STONE.defaultBlockState();
        BlockState air = Blocks.AIR.defaultBlockState();
        BlockAndTintGetter world = (BlockAndTintGetter) Proxy.newProxyInstance(
                BlockAndTintGetter.class.getClassLoader(), new Class<?>[]{BlockAndTintGetter.class},
                (proxy, method, arguments) -> {
                    if (method.getName().equals("getBlockState")) {
                        return cells.contains(arguments[0]) ? state : air;
                    }
                    throw new UnsupportedOperationException(method.getName());
                });
        BlockPos origin = new BlockPos(0, 2, 0);
        for (Direction face : Direction.values()) {
            Direction north = face == Direction.UP ? Direction.NORTH
                    : face == Direction.DOWN ? Direction.SOUTH : Direction.UP;
            Direction east = switch (face) {
                case NORTH -> Direction.WEST;
                case EAST -> Direction.NORTH;
                case WEST -> Direction.SOUTH;
                default -> Direction.EAST;
            };
            BlockPos west = origin.relative(east.getOpposite());
            BlockPos diagonal = west.relative(north);
            BlockPos obstacle = diagonal.relative(face);
            cells.clear();
            cells.add(origin);
            cells.add(west);
            cells.add(origin.relative(north));
            cells.add(diagonal);
            blocking[face.ordinal()] = true;
            requireMask(model, world, origin, state, property, face, 137);
            requireMask(model, world, west, state, property, face, 19);
            cells.add(obstacle);
            requireMask(model, world, origin, state, property, face, 9);
            requireMask(model, world, west, state, property, face, 2);
            blocking[face.ordinal()] = false;
            requireMask(model, world, origin, state, property, face, 137);
            requireMask(model, world, west, state, property, face, 19);
            blocking[face.ordinal()] = true;
            cells.remove(obstacle);
            requireMask(model, world, origin, state, property, face, 137);
            requireMask(model, world, west, state, property, face, 19);
            cells.add(diagonal.relative(face.getOpposite()));
            requireMask(model, world, origin, state, property, face, 137);
            requireMask(model, world, west, state, property, face, 19);
        }
        System.out.println("Forge spatial-blocking runtime PASS (" + checks + " checks)");
    }

    private static void requireMask(BakedModel model, BlockAndTintGetter world, BlockPos pos,
                                    BlockState state, ModelProperty<int[]> property, Direction face, int expected) {
        int actual = model.getModelData(world, pos, state, ModelData.EMPTY).get(property)[face.ordinal()];
        if (actual != expected) {
            throw new AssertionError(face + " at " + pos + " expected " + expected + ", got " + actual);
        }
        checks++;
    }
}
